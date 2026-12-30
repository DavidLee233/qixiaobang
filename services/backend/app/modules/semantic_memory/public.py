"""公开组合门面；只有已授权父问答的受信worker可执行retrieve。

HTTP不接收此处guard、运行时或正文窗口。费用核对仅关闭原尝试，永不复活
结果或重建向量。维护不发网络，索引过期最多延迟一轮物理回收但读取即时重验。
"""

from collections.abc import Callable
from datetime import datetime
from time import monotonic
from typing import Any
from sqlalchemy.orm import Session
from app.core import Principal
from app.operations import context
from app.modules.task_execution.domain import now, require
from app.modules.workspace.public import ChatAccess, TaskExecutionAccess
from app.modules.workspace.semantic_access import ConfirmedScope
from app.modules.workspace.domain import WorkspaceError
from .application import Recall
from .batching import MAX_BATCH_ROWS, AdaptiveBatch
from .index import REPAIR_LIMIT, MemoryIndex
from .infrastructure import Store
from .models import SemanticRun


def retrieve(
    session_factory: Callable[[], Session],
    actor: Principal,
    parent_id: str,
    query: str,
    guard: Callable[[Session], bool],
    *,
    runtime: Any = None,
    set_context: Callable[[Session, Principal], object] = context,
    clock: Callable[[], datetime] = now,
) -> list[dict[str, Any]]:
    from .worker import execute

    return execute(
        session_factory, actor, parent_id, query, guard, runtime=runtime, set_context=set_context, clock=clock
    )


def details(session: Session, actor: Principal, parent_id: str) -> list[dict[str, Any]]:
    row = Store(session, actor).parent(parent_id)
    return Recall(session, actor).accounting.details(row.id) if row else []


def close_usage(
    session: Session,
    actor: Principal,
    identifier: str,
    state: str,
    lease_token: str | None,
    source_fingerprint: str,
) -> None:
    """仅运营已核实的原费用收口；验证绑定和阶段存在，不接受客户金额或成果。"""
    recall = Recall(session, actor)
    row = recall.store.get(identifier)
    require(row is not None and row.fingerprint == source_fingerprint, "TASK_USAGE_REVIEW_CONFLICT")
    charge = recall.accounting.store.by_token(lease_token or "")
    require(
        charge is not None
        and charge.task_id == identifier
        and charge.stage in {"memory_embedding", "memory_rerank"},
        "TASK_USAGE_REVIEW_CONFLICT",
    )
    assert row is not None
    if row.status == "unknown" and state != "review":
        row.status, row.error_code, row.result_ids = "failed", "semantic_usage_closed", []
        session.flush()


def invalidate(session: Session, actor: Principal, source_id: str | None = None) -> int:
    """已持本人scope的工作区写用例调用，同事务删除派生向量，不改运行/账务。"""
    return Store(session, actor).invalidate(source_id)


def invalidate_sources(session: Session, actor: Principal, source_ids: tuple[str, ...]) -> int:
    """受信来源写用例在本人锁内批量失效；与来源变更共享事务和回滚边界。

    本门面不判断会议关系、不扩大来源授权，也不删除执行/用量核对事实。
    来源关系由workspace自行读取，语义模块只拥有派生向量删除权限。
    """
    return Store(session, actor).invalidate_sources(source_ids)


def saved_results(session: Session, actor: Principal, parent_id: str, query: str) -> list[dict[str, Any]]:
    """文档轮询重新领取只复用已完成结果；不新建尝试、不取得新发送许可。"""
    recall = Recall(session, actor)
    scope = ConfirmedScope(session, actor)
    recall.allowed()
    row = recall.store.parent(parent_id)
    require(row is not None and row.status == "succeeded", "semantic_source_changed")
    assert row is not None
    return recall.replay(row, query, scope)


MAINTENANCE_BATCH_SIZE = MAX_BATCH_ROWS
# 仅供隔离回归还原原始逐页 SQL 和动态档位，无线上配置入口。
HOT_WINDOWS = True


def _scope_after_lock(recall: Recall) -> tuple[ConfirmedScope, dict[str, Any]] | None:
    """两种维护入口均已取得本人锁；在新语句中重查同意、注销状态及当前模型空间。

    失权时保留本人锁用于全量失效。仅捕获工作区的授权拒绝，数据库和路由
    查询异常必须向上抛出，不能把一次暂时失败解释为应当删除所有向量。
    """
    try:
        scope = ConfirmedScope(recall.s, recall.actor)
    except WorkspaceError:
        return None
    route = recall.runtime.snapshot(recall.s, "memory_embedding")
    return (scope, route) if route else None


def maintain_batched(
    factory: Callable[[], Session], actor: Principal, *, clock: Callable[[], datetime] = now
) -> int:
    """后台向量维护：每批一个短事务，返回本轮已提交的删除总数，不触碰账本。

    工作区写操作和本批共用本人锁。批间允许新写入、删源与撤权；下一批使用
    新会话、新 RLS 上下文和新的授权范围，绝不按上一批的失效清单执行删除。
    已扫过的变更、超出首批边界的新增留待下一轮；在线读取始终独立验源。
    异常只回滚当前批并终止本轮，下次从头重验；游标不落库、不进入任务消息。
    """
    batches = AdaptiveBatch(MAINTENANCE_BATCH_SIZE)
    after: str | None = None
    last: str | None = None
    remaining = 0
    repairs = REPAIR_LIMIT
    cleaned = 0
    while True:
        with factory() as session, session.begin():
            context(session, actor)
            recall = Recall(session, actor, clock=clock)
            # 只拿争用信号，不缓存身份或上段授权。成功返回一定持有本人锁；
            # 同一问在不同事务间可能撤权，因此每段在等锁结束后重新检查。
            repository = ChatAccess(session, actor).store
            requested = monotonic()
            contended = repository.lock_for_maintenance()
            acquired = monotonic()
            access = _scope_after_lock(recall)
            store = recall.store
            if access is None:
                # 必须覆盖此前已提交的区间。撤权后不读取坐标或来源，不按旧游标续扫。
                return cleaned + store.invalidate()
            scope, route = access
            if last is None:
                remaining, last = store.maintenance_bounds()
                if last is None:
                    return cleaned
            index = MemoryIndex(store, route, repair_limit=repairs)
            base = batches.choose(contended)
            preview = HOT_WINDOWS and index.prepare_window(base)
            limit = min(remaining, batches.window_limit(base) if preview else base)
            count = store.restrict_maintenance(after, last, limit)
            if not count:
                return cleaned
            assert store.window is not None
            removed = index.prune(scope)
            through = store.window.through
        # 只有提交成功才更新反馈、游标和补写预算。使用单调钟，计入验源、
        # 写回与提交确认，但不含本人锁排队；不得用可冻结的业务时间估算耗时。
        batches.committed(
            count, monotonic() - acquired, wait_seconds=acquired - requested, verified=index.verified_window
        )
        cleaned += removed
        remaining -= count
        after, repairs = through, index.repairs_left
        # 热窗遇冷时可能只选满普通批。不能把少于试探上限误判为库尾。
        if count < base or not remaining or after == last:
            return cleaned


def _expire_runs(recall: Recall) -> None:
    recall.accounting.lock_cleanup_pools()
    for run in recall.s.scalars(recall.store.runs().where(SemanticRun.status == "running")):
        if recall.expired(run):
            recall.abort(run, "semantic_interrupted")


def maintain_runs(session: Session, actor: Principal, *, clock: Callable[[], datetime] = now) -> None:
    """在后续业务清理事务重建本人→已有企业→账本锁序，失权仍须收口过期用量。"""
    TaskExecutionAccess(session, actor).lock()
    _expire_runs(Recall(session, actor, clock=clock))


def maintain(session: Session, actor: Principal, *, clock: Callable[[], datetime] = now) -> int:
    """保留调用者控制提交的整轮入口；不能在已有业务事务中间提交或切换会话。"""
    recall = Recall(session, actor, clock=clock)
    ChatAccess(session, actor).store.lock()
    access = _scope_after_lock(recall)
    if access is None:
        cleaned = recall.store.invalidate()
    else:
        scope, route = access
        cleaned = MemoryIndex(recall.store, route).prune(scope)
    _expire_runs(recall)
    return cleaned
