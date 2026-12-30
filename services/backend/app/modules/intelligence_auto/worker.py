"""持久采集worker：短事务领取/逐次许可/原子交接，搜索及网页读取在事务外。

队列只负责唤醒，身份从维护目录取得，不传查询、URL或Key。已许可的采集
中断后进入未知并暂停周期；数据库异常向上抛出，不把失败提交伪装成功或重搜。
合成测试可显式注入配置/端口/时钟，生产组合根不从HTTP接受这些对象。
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
import logging
from uuid import NAMESPACE_URL, uuid5
from sqlalchemy.orm import Session
from app.core import Principal, engine
from app.identity import maintenance_subjects
from app.operations import context
from app.modules.evidence_admin.public import CallDenied, Kind, metered_call
from app.modules.task_usage.runtime import ModelRuntime, Runtime
from app.modules.task_execution.domain import ExecutionError
from app.providers.common import ErrorCode, ProviderError
from .domain import AutoError, Evidence, Scan, aware, now
from .public import Automation
from .runtime import AutoConfig, Clients, collect, effective, load_config


def process_one(
    factory: Callable[[], Session],
    actor: Principal,
    identifier: str,
    *,
    config_factory: Callable[[str], AutoConfig] = load_config,
    clients: Clients | None = None,
    clock: Callable[[], datetime] = now,
    model_runtime: Runtime | None = None,
) -> bool:
    """本次只处理一个采集意图；已外发记录没有自动重试路径。

    配置stat/密钥及外部端口不跨数据库事务持有。模型预检只核对独立用途路由，
    不解析Key到队列；正式帮豆/token预留仍在现有模型任务worker领取时完成。
    """
    config = config_factory(actor.tenant_id)
    row: Scan | None = None
    try:
        with factory() as session, session.begin():
            context(session, actor)
            config = effective(session, config)
            stamp = config.stamp() if config.ready else ""
            service = Automation(session, actor, clock=clock)
            row = service.claim(identifier, stamp)
            if row is None:
                return False
        assert row.lease_token is not None
        token = row.lease_token
        # 领取先独立提交。模型预检失败时仍可凭已提交租约收口，避免回滚领取后
        # 误判成别人的租约并把同一意图永远留在queued反复预检。
        with factory() as session, session.begin():
            context(session, actor)
            service = Automation(session, actor, clock=clock)
            row = service.running(identifier, token, stamp)
            runtime = model_runtime or ModelRuntime()
            snapshot = runtime.snapshot(session, "intelligence")
            if snapshot is None:
                service.stop(row, "blocked", "model_not_ready")
                return True
            runtime.validate(session, "intelligence", snapshot)

        def preflight(kind: Kind, step: int) -> AbstractContextManager[None]:
            # 先在事务外重读部署配置的代次，再开短事务验权及提交本次出站许可。
            deployed = config_factory(actor.tenant_id)

            def authorize(session: Session) -> None:
                context(session, actor)
                current = effective(session, deployed)
                current_stamp = current.stamp() if current.ready else ""
                Automation(session, actor, clock=clock).permit(identifier, token, current_stamp, kind)

            # 额度不足时连同步骤计数和 dispatched 标记一起回滚。已发送的
            # 其他步骤不退款，禁止以部分页面创建后续模型任务。
            route = {"search": config.search, "web": config.web}[kind]
            return metered_call(factory, authorize, "intelligence", identifier, kind, step, route)

        pages = collect(
            queries=row.queries,
            since=row.since,
            until=row.until,
            config=config,
            preflight=preflight,
            clients=clients,
        )
        evidence = tuple(
            Evidence(
                str(uuid5(NAMESPACE_URL, f"qxb:auto-evidence:{identifier}:{page.url}")),
                identifier,
                page.title,
                page.content,
                page.url,
                page.published_at,
                page.fetched_at,
                page.fingerprint,
            )
            for page in pages
        )
        current = config_factory(actor.tenant_id)
        with factory() as session, session.begin():
            context(session, actor)
            current = effective(session, current)
            current_stamp = current.stamp() if current.ready else ""
            Automation(session, actor, clock=clock).finish(identifier, token, current_stamp, evidence)
        return True
    except (AutoError, ProviderError, ExecutionError, CallDenied) as exc:
        # 只处理已知安全业务错误。连接/提交异常不进入这里，原许可留待过期收口。
        with factory() as session, session.begin():
            context(session, actor)
            service = Automation(session, actor, clock=clock)
            service.access.lock()
            current_row = service.store.scan(identifier)
            if current_row.status not in {"queued", "running"}:
                return False
            # 不能用旧worker异常覆盖新租约，或抢停正在别处执行的同一记录。
            if row is not None and current_row.lease_token != row.lease_token:
                return False
            if row is None and current_row.status == "running":
                # 领取前验权失败时没有本进程token：活跃租约仍由原worker收尾；
                # 已过期且未许可的记录可安全停止，不能永远残留running。
                if current_row.lease_until is not None and aware(current_row.lease_until) > clock():
                    return False
            if isinstance(exc, CallDenied):
                # 普通限流不改变下一周期。若发送后的许可已经过期，仍按
                # 结果未知暂停，不能把迟到回执视为「本次未发出」。
                if exc.code == "external_sources_interrupted":
                    status, reason = "unknown", "collection_outcome_unknown"
                else:
                    status, reason = "blocked", exc.code
            elif isinstance(exc, ProviderError):
                uncertain = exc.code in {ErrorCode.TIMEOUT, ErrorCode.UNKNOWN_OUTCOME, ErrorCode.UPSTREAM}
                status = "unknown" if current_row.dispatched and uncertain else "failed"
                reason = "collection_outcome_unknown" if status == "unknown" else f"provider_{exc.code.value}"
            else:
                status, reason = "cancelled", exc.code
            service.stop(current_row, status, reason)
        return True


def process_owner(
    factory: Callable[[], Session],
    actor: Principal,
    *,
    config_factory: Callable[[str], AutoConfig] = load_config,
    clients: Clients | None = None,
    clock: Callable[[], datetime] = now,
    model_runtime: Runtime | None = None,
) -> dict[str, int]:
    """一主体有界扫描；部署未就绪直接返回，不创建周期或请求客户端。"""
    config = config_factory(actor.tenant_id)
    if not config.enabled:
        return {"created": 0, "processed": 0}
    created = 0
    with factory() as session, session.begin():
        context(session, actor)
        config = effective(session, config)
        service = Automation(session, actor, clock=clock)
        try:
            # 停用后不发新意图。旧的排队或过期租约仍走原状态机取消或转未知。
            if config.ready:
                created = int(service.issue(config.stamp(), config.daily_scans) is not None)
        except AutoError as exc:
            # 授权改变后暂停计划，需本人明确保存新配置，不自动重新同意。
            schedule = service.store.schedule()
            if schedule.version and schedule.enabled:
                schedule.attention = exc.code
                service.store.save_schedule(schedule, schedule.version)
        pending = service.store.pending(clock())
    processed = sum(
        int(
            process_one(
                factory,
                actor,
                identifier,
                config_factory=config_factory,
                clients=clients,
                clock=clock,
                model_runtime=model_runtime,
            )
        )
        for identifier in pending
    )
    return {"created": created, "processed": processed}


def process_batch() -> dict[str, int]:
    """单beat定期唤醒，多worker仍由scope锁/slot唯一键判重；默认不出站。

    每页100个合法维护主体，单主体最多20条待处理采集；日志仅失败计数/异常
    类型，不输出用户、关键词、URL或响应。实际受管模型另由business_tasks处理。
    """
    offset, created, processed, failed = 0, 0, 0, 0
    while True:
        with Session(engine) as session:
            actors = maintenance_subjects(session, offset)
        for actor in actors:
            try:
                result = process_owner(lambda: Session(engine), actor)
                created += result["created"]
                processed += result["processed"]
            except Exception as exc:
                failed += 1
                logging.getLogger(__name__).warning(
                    "intelligence_auto_failed error_type=%s", type(exc).__name__
                )
        if len(actors) < 100:
            break
        offset += 100
    return {"created": created, "processed": processed, "failed": failed}
