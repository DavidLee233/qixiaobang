"""可被现有 jobs 主代理调用的单任务驱动，不自行注册 Celery 或扫描跨租户正文。

prepare/authorize/finalize 各用新的短 Session；外部调用时没有活动 Session。
不使用自动重试。成功响应后终结数据库失败应向上抛出，恢复只核对原执行事实，
不能通过重新运行函数再次发送。ASR 和纪要各处理一轮，queued 是持久续跑意图。
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.task_usage.policy import MANAGED_PROVIDER
from app.operations import context
from app.providers.common import ProviderError
from .domain import ExecutionError, ObservedFailure, RejectedBeforeExecution, Work, now
from .handlers import Providers, prepare_call
from .ports import TaskAccess, Accounting
from .public import TaskExecution, accounting_for


def process_task(
    session_factory: Callable[[], Session],
    actor: Principal,
    task_id: str,
    access_factory: Callable[[Session, Principal], TaskAccess],
    providers: Mapping[str, Providers],
    *,
    set_context: Callable[[Session, Principal], object] = context,
    clock: Callable[[], datetime] = now,
    accounting_factory: Callable[[Session, Principal], Accounting | None] | None = None,
    resolve_provider: Callable[[Session, Principal, Work], Providers] | None = None,
) -> bool:
    """处理一个阶段；True 表示已领取，False 也可能已回写 blocked/恢复未知。

    actor 来自受信主体目录，task_id 仅定位不提供越权能力。provider 客户端必须
    显式注入；本模块不构造真实客户端、不读部署配置或更改 NAS。测试关闭 RLS
    设置仅用于独立 SQLite 夹具，生产保留默认事务局部身份上下文。
    """

    def service(session: Session) -> TaskExecution:
        set_context(session, actor)
        return TaskExecution(session, actor, access_factory(session, actor), clock, accounting_factory)

    def available(key: str, stage: str) -> bool:
        if resolve_provider is not None:
            return key == MANAGED_PROVIDER and stage in {"report", "transcribe", "minutes", "intelligence"}
        client = providers.get(key)
        return client is not None and client.supports(stage)

    with session_factory() as session, session.begin():
        work = service(session).prepare(task_id, available)
    if work is None:
        return False
    try:
        # 客户端和请求构造尚未出站，失败可明确归为许可前失败。
        if resolve_provider is not None:
            with session_factory() as session, session.begin():
                set_context(session, actor)
                client = resolve_provider(session, actor, work)
        else:
            client = providers[work.provider_key]
        call = prepare_call(work, client)
    except (ExecutionError, ProviderError):
        with session_factory() as session, session.begin():
            service(session).finalize(work, error="invalid_request")
        return True
    quota_day = None
    with session_factory() as session, session.begin():
        if not service(session).authorize(work):
            return True
        if work.provider_key == MANAGED_PROVIDER:
            # 仍持本人锁，按本次租约、任务和阶段读取已获许可的原预留日。不能
            # 从领取时间或提交时间推算：锁等待可能跨日，续跑还可能复用早先预留。
            # 只带日期出事务；查询失败让本次许可整体回滚，不能降级为未受管调用。
            quota_day = accounting_for(session, actor).charge(work).quota_day
    # 许可写入到真正出站之间可能跨过租约截止点或 UTC 零点。两项共用一次
    # 采样，无时区的旧注入时钟按 UTC 解读，不使用主机日期。无预留的任务只验
    # 租约。已提交许可统一按未知收口，保留原日待核账，不能释放后自动重发。
    instant = clock()
    utc = instant.astimezone(UTC) if instant.tzinfo is not None else instant
    if (work.lease_until is not None and instant >= work.lease_until) or (
        quota_day is not None and utc.date().isoformat() != quota_day
    ):
        with session_factory() as session, session.begin():
            service(session).finalize(work, error="unknown")
        return True
    outcome, error, observed_usage = None, None, None
    try:
        outcome = call()
    except RejectedBeforeExecution:
        error = "rejected"
    except ObservedFailure as exc:
        error, observed_usage = "invalid_result", exc.usage
    except ExecutionError:
        error = "invalid_result"
    except ProviderError as exc:
        # invalid_result 表示已收到但不可采纳；timeout/upstream 等不能证明未执行。
        error = "invalid_result" if exc.code.value == "invalid_result" else "unknown"
    except Exception:
        # 不打印原异常：它可能包含 Prompt、音频地址或上游认证信息。
        error = "unknown"
    with session_factory() as session, session.begin():
        service(session).finalize(work, outcome, error=error, usage=observed_usage)
    return True
