"""可被现有 jobs 主代理调用的单任务驱动，不自行注册 Celery 或扫描跨租户正文。

prepare/authorize/finalize 各用新的短 Session；外部调用时没有活动 Session。
不使用自动重试。成功响应后终结数据库失败应向上抛出，恢复只核对原执行事实，
不能通过重新运行函数再次发送。ASR 和纪要各处理一轮，queued 是持久续跑意图。
"""

from collections.abc import Callable, Mapping
from datetime import datetime

from sqlalchemy.orm import Session

from app.core import Principal
from app.operations import context
from app.providers.common import ProviderError
from .domain import ExecutionError, ObservedFailure, RejectedBeforeExecution, Work, now
from .handlers import Providers, prepare_call
from .ports import TaskAccess, Accounting
from .public import TaskExecution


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
            from app.modules.task_usage.policy import MANAGED_PROVIDER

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
    with session_factory() as session, session.begin():
        authorized = service(session).authorize(work)
    if not authorized:
        return True
    # 许可提交也可能因锁或调度挂起而跨过截止点。过期后绝不再发起调用；由于
    # 许可已提交，沿原租约走保守核对，不能把它当作许可前的确定失败再次排队。
    if work.lease_until is not None and clock() >= work.lease_until:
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
