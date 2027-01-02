"""问答后台组合根：领取提交→单次受控网络→独立终结事务。

队列载荷不含用户输入、URL或Key，不接收客户端主张的身份。逐主体设置RLS，
处理数有界，失败仅记录异常类型；不得让Celery默认打印Work或厂商错误正文。
进程被强杀时根据已持久化的模型发送许可恢复用量，不启用Celery自动重试。
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any
import logging
from sqlalchemy.orm import Session
from app.core import Principal, engine
from app.identity import maintenance_subjects
from app.operations import context
from app.modules.evidence_admin.public import Kind, metered_call
from app.modules.model_admin.config import allowed_hosts
from app.providers.chat import ChatProvider, ChatRequest, ChatResult, StreamingChatProvider
from app.providers.common import ProviderError
from app.providers.media import ProviderJob
from .execution import ExecutionRepository, Work
from .models import now
from .source_config import source_config
from .supplemental import Providers, SourceFailure, gather, providers


def provider(work: Work) -> ChatProvider:
    """组合根按已冻结协议选择策略；业务用例始终只使用ChatProvider端口。"""
    from app.providers.adapters.factory import ChatAdapterConfig, build_chat
    from app.providers.adapters.streaming import build_streaming_chat

    build = build_streaming_chat if work.snapshot.get("stream") else build_chat
    return build(
        ChatAdapterConfig(
            base_url=str(work.snapshot["base_url"]),
            model_id=str(work.snapshot["model_id"]),
            api_key=work.api_key,
            timeout_seconds=int(work.snapshot["timeout_seconds"]),
            allowed_hosts=tuple(allowed_hosts()),
            vendor=str(work.snapshot["vendor"]),
            protocol=str(work.snapshot["protocol"]),
            output_limit_field=str(work.snapshot["output_limit_field"]),
        )
    )


def consume_stream(
    client: ChatProvider,
    actor: Principal,
    work: Work,
    request: ChatRequest,
    refs: list[dict[str, Any]] | None,
    status: dict[str, str] | None,
) -> ChatResult:
    """单次流消费；累计快照和结账分离，断流绝不切换普通生成或重新发送。

    每个片段提交前重验停止/授权/来源，连接读取不占数据库事务。临时正文有
    1 MiB 和 4096 片段双上限；只接受一次完整终结且全文一致。关闭连接只是
    停止本端消费，不证明供应商未计费，异常由统一终结路径保留待核对预留。
    """
    if not isinstance(client, StreamingChatProvider):
        raise ValueError("streaming_not_supported")
    fragments: list[str] = []
    size = count = 0
    result: ChatResult | None = None
    stream = client.stream(request)
    try:
        for event in stream:
            count += 1
            if count > 4096 or result is not None:
                raise ValueError("invalid_stream_sequence")
            if event.kind == "completed":
                result = event.result
                if result is None or result.text != "".join(fragments):
                    raise ValueError("invalid_stream_result")
                continue
            size += len(event.delta.encode("utf-8"))
            if size > 1048576:
                raise ValueError("stream_too_large")
            fragments.append(event.delta)
            with Session(engine) as session, session.begin():
                context(session, actor)
                if not ExecutionRepository(session, actor).progress(work, "".join(fragments), refs, status):
                    raise ValueError("stream_stopped_or_source_changed")
    finally:
        close = getattr(stream, "close", None)
        if callable(close):
            close()
    if result is None:
        raise ValueError("incomplete_stream")
    return result


def _provider_failure(exc: Exception) -> str:
    """装配和生成均沿用保守的未知处理，不泄露原异常，也不把异常当作零用量。"""
    if isinstance(exc, ProviderError):
        return exc.code.value
    logging.getLogger(__name__).warning("chat_provider_failed error_type=%s", type(exc).__name__)
    return "execution_result_unknown"


def process_subject(
    actor: Principal,
    factory: Callable[[Work], ChatProvider] = provider,
    sources_factory: Callable[..., Providers] = providers,
) -> bool:
    """一次主体最多一个任务；测试替身仅由组合根注入，HTTP无此入口。"""
    with Session(engine) as session, session.begin():
        context(session, actor)
        claimed = ExecutionRepository(session, actor).claim()
    if claimed is None:
        return False
    work = claimed
    # 领取提交时可能跨 UTC 零点。工厂尚未构造，能确认未出站，安全取消并释放。
    if work.quota_day != now().date().isoformat():
        with Session(engine) as session, session.begin():
            context(session, actor)
            ExecutionRepository(session, actor).cancel_before_send_on_day_change(work)
        return True
    if work.snapshot.get("semantic_memories"):
        from app.modules.semantic_memory.public import retrieve
        from app.modules.task_execution.domain import ExecutionError
        from app.modules.workspace.domain import WorkspaceError

        try:

            def semantic_guard(session: Session) -> bool:
                return ExecutionRepository(session, actor).sources_preflight(work)

            with Session(engine) as session, session.begin():
                context(session, actor)
                repository = ExecutionRepository(session, actor)
                parent = repository.runs.get(work.run_id)
                query = repository.access.chat_context(
                    parent["conversation_id"], parent["message_id"], int(work.snapshot["max_input_bytes"])
                )[-1]["content"][:2000]
            rows = retrieve(lambda: Session(engine), actor, work.run_id, query, semantic_guard)
            with Session(engine) as session, session.begin():
                context(session, actor)
                updated = ExecutionRepository(session, actor).apply_semantic(work, rows)
            if updated is None:
                raise ExecutionError("semantic_source_changed")
            work = updated
        except (ExecutionError, WorkspaceError):
            with Session(engine) as session, session.begin():
                context(session, actor)
                ExecutionRepository(session, actor).fail_semantic(work)
            return True
    # 上一个with已经提交并关闭Session，此处不持数据库事务跨越网络等待。
    result, error = None, None
    request, source_refs, source_status = work.request, None, None
    if intent := work.snapshot.get("sources"):
        # 仅加载已发布路由，装配凭据和执行网络请求时不再持有数据库连接。
        with Session(engine) as session, session.begin():
            context(session, actor)
            config = source_config(actor.tenant_id, session)
        source_status = dict(work.snapshot["source_status"])

        def authorize(session: Session) -> None:
            context(session, actor)
            if config.stamp(intent) != work.snapshot.get("source_routes") or not ExecutionRepository(
                session, actor
            ).sources_preflight(work):
                raise SourceFailure("external_sources_preflight_failed", source_status or {})

        def preflight() -> None:
            # 工厂装配和 MinerU 子步骤只复验资料授权，不发放模型许可、不重复计次。
            with Session(engine) as session, session.begin():
                authorize(session)

        def permit(kind: Kind, step: int) -> AbstractContextManager[None]:
            route = {"search": config.search, "web": config.web, "document": config.document}[kind]
            return metered_call(
                lambda: Session(engine), authorize, "decision", work.run_id, kind, step, route
            )

        try:
            preflight()
            prepared = gather(
                request=request,
                run_id=work.run_id,
                snapshot=work.snapshot,
                ref=work.document,
                data=work.document_data,
                clients=sources_factory(config, intent, preflight),
                permit=permit,
                web_hosts=config.web_hosts,
            )
            if isinstance(prepared, ProviderJob):
                with Session(engine) as session, session.begin():
                    context(session, actor)
                    ExecutionRepository(session, actor).defer_document(work, prepared)
                return True
            request, source_refs, source_status = prepared.request, prepared.refs, prepared.status
            # 构造客户端前先复核来源；构造期间也可能换日或被接管，发送权留到最后发放。
            preflight()
        except Exception as exc:
            # 模型还未发送，能确定应释放模型预算。外部供应商不承诺撤销或零费用。
            if isinstance(exc, SourceFailure):
                code, source_status = exc.code, exc.status
            else:
                code = "external_sources_failed"
                logging.getLogger(__name__).warning("chat_sources_failed error_type=%s", type(exc).__name__)
            source_status = {
                **source_status,
                "search": "failed" if source_status["search"] == "pending" else source_status["search"],
                "web": "summary_only" if source_status["web"] == "pending" else source_status["web"],
                "document": "failed"
                if source_status["document"] in {"pending", "processing"}
                else source_status["document"],
            }
            with Session(engine) as session, session.begin():
                context(session, actor)
                ExecutionRepository(session, actor).fail_sources(work, code, source_status)
            return True
    elif (
        work.snapshot.get("use_company_profile")
        or work.snapshot.get("use_memories")
        or work.snapshot.get("stream")
        or work.snapshot.get("capability_skill")
    ):
        # 本地档案/记忆也需要在模型前再次复核；不是只有联网资料才有授权
        # 变更窗口。失效的配置不应进入工厂，装配成功后再统一取得发送许可。
        with Session(engine) as session, session.begin():
            context(session, actor)
            repository = ExecutionRepository(session, actor)
            if not repository.sources_preflight(work):
                repository.cancel_before_model(work)
                return True
    try:
        client = factory(work)
    except Exception as exc:
        error = _provider_failure(exc)
    else:
        # 工厂只装配客户端，尚未调用生成端口。普通和流式问答都在这里重新核对
        # 当前领取代次、授权与原 UTC 日；过期或已接管的工作项绝不能再发出请求。
        # 数据库异常必须向上抛出并回滚，不可被供应商异常分支误记为已发生用量。
        with Session(engine) as session, session.begin():
            context(session, actor)
            repository = ExecutionRepository(session, actor)
            if not repository.sources_preflight(work, model_dispatch=True):
                if work.quota_day != now().date().isoformat():
                    repository.cancel_before_send_on_day_change(work)
                else:
                    repository.cancel_before_model(work)
                return True
            deadline = repository.dispatch_deadline
        # 提交或恢复调度可能跨 UTC 日、超过失联接管时限。此处仅挡住首次调用，
        # 不拒收已经发出的跨日结果。许可已落库，不能走未发送取消或推断零费用；
        # 沿用下方未知用量收口，若已被接管则由领取代次及任务状态阻止重复记账。
        sending_at = now()
        if deadline is None or sending_at >= deadline or sending_at.date().isoformat() != work.quota_day:
            error = "worker_interrupted_usage_unknown"
        else:
            try:
                result = (
                    consume_stream(client, actor, work, request, source_refs, source_status)
                    if work.snapshot.get("stream")
                    else client.generate(request)
                )
            except Exception as exc:
                error = _provider_failure(exc)
    with Session(engine) as session, session.begin():
        context(session, actor)
        ExecutionRepository(session, actor).finish(
            work,
            result,
            error,
            source_refs=source_refs,
            source_status=source_status,
        )
    return True


def process_batch() -> dict[str, int]:
    """主体目录每页100个、每轮最多处理20项；按主体恢复，不跨用户取任务正文。"""
    processed, failed, offset = 0, 0, 0
    while processed < 20:
        with Session(engine) as session:
            actors = maintenance_subjects(session, offset)
        for actor in actors:
            try:
                processed += int(process_subject(actor))
            except Exception as exc:
                failed += 1
                logging.getLogger(__name__).warning("chat_job_failed error_type=%s", type(exc).__name__)
            if processed >= 20:
                break
        if len(actors) < 100 or processed >= 20:
            break
        offset += 100
    return {"processed": processed, "failed": failed}
