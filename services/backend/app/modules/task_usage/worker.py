"""受管任务组合根；生产会议/报告/情报均经预算端口，不以客户端映射绕过账本。"""

from collections.abc import Callable
from datetime import datetime
from sqlalchemy.orm import Session
from app.core import Principal
from app.operations import context
from app.modules.task_execution.domain import Work, now
from app.modules.task_execution.handlers import Providers
from app.modules.task_execution.ports import TaskAccess
from app.modules.task_execution.worker import process_task
from .application import Accounting
from .runtime import ModelRuntime, Runtime
from .audio import prepare_audio
from .policy import load_policy


def process_managed_task(
    session_factory: Callable[[], Session],
    actor: Principal,
    task_id: str,
    access_factory: Callable[[Session, Principal], TaskAccess],
    *,
    runtime: Runtime | None = None,
    set_context: Callable[[Session, Principal], object] = context,
    clock: Callable[[], datetime] = now,
    preflight_audio: bool = True,
) -> bool:
    """不在数据库事务里调用generate/transcribe；注入替身只改变客户端，不绕计量。"""
    # 测试可给纯端口音频显式关闭物理预检；生产组合根不传此参数，默认强制。
    # 关闭受管执行/企业准入后不因旧队列继续读音频；原prepare仍会明确阻塞任务。
    policy = load_policy()
    if preflight_audio and policy.enabled and actor.tenant_id in policy.allowed_tenants:
        proceed, reader = prepare_audio(session_factory, actor, task_id, access_factory, set_context, clock)
        if not proceed:
            return False
        runtime = runtime or ModelRuntime(read_audio=reader)
    runtime = runtime or ModelRuntime()

    def accounting(session: Session, owner: Principal) -> Accounting:
        return Accounting(session, owner, runtime, clock)

    def resolve(session: Session, owner: Principal, work: Work) -> Providers:
        return accounting(session, owner).resolve_provider(work)

    return process_task(
        session_factory,
        actor,
        task_id,
        access_factory,
        {},
        set_context=set_context,
        clock=clock,
        accounting_factory=accounting,
        resolve_provider=resolve,
    )
