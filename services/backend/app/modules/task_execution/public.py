"""主会接线的稳定门面；请求事务和既有 workspace Task 必须一起提交。

不在此处注册 HTTP、Celery、路由或实际厂商。构造 access 的职责属于宿主，
它必须实现授权来源读取与同事务 publish；缺任一能力时不要启用该产品入口。
"""

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.core import Principal
from .application import Service
from .domain import ExecutionError, Snapshot, Source, SourceRef, now
from .infrastructure import Repository
from .ports import TaskAccess, Accounting

if TYPE_CHECKING:
    from app.modules.task_usage.application import Accounting as TaskAccounting

__all__ = ["TaskExecution", "TaskAccess", "SourceRef", "Source", "Snapshot", "ExecutionError"]


def accounting_for(session: Session, actor: Principal) -> "TaskAccounting":
    """组合根默认强制真实账本守卫；纯生命周期测试可显式注入空端口工厂。"""
    from app.modules.task_usage.application import Accounting as TaskAccounting

    return TaskAccounting(session, actor)


class TaskExecution(Service):
    """公开用例继承明确签名：enqueue/get/retry/cancel/purge。

    Session 不得跨 worker 的外部 IO；prepare/authorize/finalize 由 worker 使用。
    actor 必须来自认证或维护主体目录，不能相信 HTTP 请求或队列给出的任意身份。
    """

    def __init__(
        self,
        session: Session,
        actor: Principal,
        access: TaskAccess,
        clock: Callable[[], datetime] = now,
        accounting_factory: Callable[[Session, Principal], Accounting | None] | None = None,
    ):
        factory = accounting_factory or accounting_for
        super().__init__(Repository(session, actor), access, clock, factory(session, actor))


def clean_sources(
    session: Session, actor: Principal, access: TaskAccess, *, all_records: bool = False
) -> int:
    """注销同事务清理，或维护时清理失效来源；保留幂等最小记录。

    作用域锁先于执行意图行。仅业务拒绝可认定来源失效，数据库异常向上传播，
    不能因短暂数据库错误误删成果。读取路径已即时屏蔽；维护清除持久冗余。
    """
    repository = Repository(session, actor)
    access.lock()
    accounting = accounting_for(session, actor)
    if accounting is not None:
        # 批量入口在逐任务读取/收尾前锁齐日期并集；否则 UUID 分页会把旧日锁
        # 留到新日锁之后。复用同一会计实例与事务，生命周期测试仍可显式置空。
        accounting.lock_cleanup_pools()
    execution = TaskExecution(session, actor, access, accounting_factory=lambda _s, _a: accounting)
    if all_records:
        offset = 0
        while True:
            identifiers = repository.retained(offset, 100)
            for identifier in identifiers:
                if execution.accounting:
                    row = repository.get(identifier)
                    usage = execution.accounting.interrupt(identifier, row.lease_token, row.dispatched)
                    if usage is not None:
                        # 宿主已清理时不能publish；先保存已释放/待核对状态，再统一去正文。
                        before = row.version
                        row.usage_state, row.version = usage, before + 1
                        repository.save(row, before)
            if len(identifiers) < 100:
                break
            offset += 100
        return repository.redact()
    offset, cleaned = 0, 0
    while True:
        identifiers = repository.retained(offset, 100)
        for identifier in identifiers:
            row = repository.get(identifier)
            if row.status == "cancelled" and row.result is None and row.checkpoint is None:
                continue
            invalid: bool = False
            if not invalid and row.fingerprint is not None:
                try:
                    execution.capture(row)
                except ExecutionError:
                    invalid = True
            if invalid:
                execution.purge(identifier)
                cleaned += 1
        if len(identifiers) < 100:
            return cleaned
        offset += 100
