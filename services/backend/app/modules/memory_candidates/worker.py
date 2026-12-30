"""模型记忆提取组合根：短事务领取/装配/许可/终结，供应商调用在事务外。

只处理本人已逐条确认的持久意图；至多一次发送，不重试、不换厂商、不降级。
终结失败整体回滚并向上传播，后续唤醒只回收过期租约和未知费用，不重发。
"""

from collections.abc import Callable
from datetime import datetime
from sqlalchemy.orm import Session
from app.core import Principal
from app.operations import context
from app.providers.common import ProviderError
from app.providers.chat import ChatRequest
from app.modules.task_execution.domain import ExecutionError, now
from app.modules.task_usage.runtime import Runtime
from .managed import ManagedExtraction
from .model_extraction import ModelExtractor


def process_model(
    session_factory: Callable[[], Session],
    actor: Principal,
    identifier: str,
    *,
    runtime: Runtime | None = None,
    set_context: Callable[[Session, Principal], object] = context,
    clock: Callable[[], datetime] = now,
) -> bool:
    def service(session: Session) -> ManagedExtraction:
        set_context(session, actor)
        return ManagedExtraction(session, actor, runtime, clock)

    with session_factory() as session, session.begin():
        work = service(session).prepare(identifier)
    if work is None:
        return False
    try:
        with session_factory() as session, session.begin():
            client = service(session).accounting.resolve_custom(work.accounting).chat
        if client is None:
            raise ExecutionError("model_not_ready")
    except (ExecutionError, ProviderError):
        with session_factory() as session, session.begin():
            service(session).finalize(work, None, None, "model_not_ready")
        return True
    with session_factory() as session, session.begin():
        authorized = service(session).authorize(work)
    if not authorized:
        return True
    usage, error = None, None
    try:
        assert isinstance(work.accounting.request, ChatRequest) and work.candidate.content is not None
        response = client.generate(work.accounting.request)
        # 先保留可靠计量，再解析不可信正文；坏JSON不等于供应商没有收费。
        usage = {"input_tokens": response.input_tokens, "output_tokens": response.output_tokens}
        extracted = ModelExtractor().decode(work.candidate.content, response.text)
    except Exception:
        # 不回显上游异常、Prompt或Key；许可之后未知量必须保留，而不是猜零。
        extracted, error = None, "model_execution_failed"
    with session_factory() as session, session.begin():
        service(session).finalize(work, extracted, usage, error)
    return True
