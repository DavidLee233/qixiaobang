"""受管召回事务用例：来源快照、一次许可、原账本及派生索引维护。

所有者scope→已有企业scope→commerce账户→有序单位池。网络只由worker在
提交后执行。每个父任务只能建立一次尝试；取消、未知和崩溃不能重投收费。
费用与结果有效性独立：来源变更后可靠费用仍结算，结果及向量不发布。
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
import os
from typing import Any
from uuid import UUID, uuid4, uuid5
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from app.core import Principal
from app.modules.knowledge.retrieval import unit_vector
from app.modules.semantic_admin.public import SemanticRuntime
from app.modules.task_execution.domain import ExecutionError, digest, now, require
from app.modules.task_usage.application import Accounting, CustomWork
from app.modules.workspace.public import ChatAccess
from app.modules.workspace.semantic_access import ConfirmedScope
from app.modules.workspace.domain import WorkspaceError
from app.providers.common import EvidenceRef, Usage
from app.providers.retrieval import EmbeddingRequest, RerankRequest, TextChunk
from .index import Catalog, MemoryIndex, OUTBOUND_LIMIT
from .infrastructure import Store
from .models import MemoryVector, SemanticRun
from .packing import pack_vector

EMBED = "memory_embedding"
RERANK = "memory_rerank"


@dataclass(frozen=True)
class SendPermit:
    """仅携带本次许可的两个时间边界，不持有会话、供应商凭据或原始记忆。"""

    day: str
    deadline: datetime

    def valid_at(self, instant: datetime) -> bool:
        # 数据库无时区的旧值按 UTC 处理，不能随宿主的本地日期换日。
        current = instant.astimezone(UTC) if instant.tzinfo else instant.replace(tzinfo=UTC)
        deadline = self.deadline if self.deadline.tzinfo else self.deadline.replace(tzinfo=UTC)
        return current < deadline and current.date().isoformat() == self.day


@dataclass(frozen=True)
class Work:
    """一次请求内的授权正文，禁止序列化、日志和队列传输。"""

    id: str
    parent_id: str
    fingerprint: str
    query: str = field(repr=False)
    stamp: str = field(repr=False)
    rows: tuple[dict[str, Any], ...] = field(repr=False)
    routes: dict[str, Any] = field(repr=False)
    catalog: str
    count: int
    ranked: tuple[dict[str, Any], ...] = field(default=(), repr=False)


def material(query: str, stamp: str, catalog: str, routes: dict[str, Any], source_ids: list[str]) -> str:
    """全量授权摘要与本次有限补建列表分开绑定，缓存增长不改变同一父任务的意图。"""
    return digest({"query": query, "stamp": stamp, "catalog": catalog, "routes": routes, "fill": source_ids})


def chunk(work: Work, key: str, content: str) -> TextChunk:
    # 关联ID只随机派生，不向供应商传企业/用户/记忆ID；EvidenceRef仅服务端契约。
    return TextChunk(uuid5(UUID(work.id), key), content, EvidenceRef(UUID(work.id)))


def embedding_request(work: Work) -> tuple[EmbeddingRequest, tuple[str, ...]]:
    missing = tuple(row["source_id"] for row in work.rows)
    chunks = (chunk(work, "query", work.query),) + tuple(
        chunk(work, row["source_id"], row["title"] + "\n" + row["text"]) for row in work.rows
    )
    route = work.routes[EMBED]
    return EmbeddingRequest(chunks, route["model_id"], route["index_version"], route["dimensions"]), missing


class Recall:
    def __init__(
        self, session: Session, actor: Principal, runtime: Any = None, clock: Callable[[], datetime] = now
    ):
        self.s, self.actor, self.clock = session, actor, clock
        self.runtime = runtime or SemanticRuntime()
        self.store = Store(session, actor)
        self.accounting = Accounting(session, actor, self.runtime, clock)

    def allowed(self) -> None:
        require(os.environ.get("QXB_MEMORY_SEMANTIC_ENABLED", "0") == "1", "semantic_disabled")
        self.accounting.policy()

    def routes(self) -> dict[str, Any]:
        embedding = self.runtime.snapshot(self.s, EMBED)
        require(embedding is not None, "semantic_not_configured")
        return {EMBED: embedding, RERANK: self.runtime.snapshot(self.s, RERANK)}

    def replay(self, row: SemanticRun, query: str, scope: ConfirmedScope) -> list[dict[str, Any]]:
        """只重放同一份已验证结果，来源、权限或配置变更后不返回旧正文。"""
        catalog = Catalog(scope)
        selected = catalog.replay(row.result_ids)
        require(
            row.fingerprint
            == material(query, scope.stamp, catalog.fingerprint, self.routes(), row.snapshot["source_ids"]),
            "semantic_source_changed",
        )
        return selected

    def prepare(
        self, parent_id: str, query: str, guard: Callable[[Session], bool]
    ) -> Work | list[dict[str, Any]] | None:
        require(type(query) is str and 0 < len(query.strip()) <= 2000, "invalid_semantic_query", 422)
        require(type(parent_id) is str and 0 < len(parent_id) <= 36, "invalid_semantic_parent", 422)
        scope = ConfirmedScope(self.s, self.actor)
        self.allowed()
        require(guard(self.s), "semantic_parent_unavailable")
        old = self.store.parent(parent_id)
        if old is not None:
            if old.status == "running" and self.expired(old):
                self.abort(old, "semantic_interrupted")
                return None
            require(old.status == "succeeded", "semantic_attempt_unavailable")
            return self.replay(old, query, scope)
        routes = self.routes()
        catalog = Catalog(scope)
        rows = MemoryIndex(self.store, routes[EMBED]).missing(catalog, query, routes[RERANK] is not None)
        source_ids = [row["source_id"] for row in rows]
        fp = material(query, scope.stamp, catalog.fingerprint, routes, source_ids)
        identifier = str(uuid4())
        self.s.add(
            SemanticRun(
                id=identifier,
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
                parent_id=parent_id,
                fingerprint=fp,
                status="running",
                snapshot={
                    "query_digest": digest(query),
                    "stamp": scope.stamp,
                    "routes": routes,
                    "source_ids": source_ids,
                    "catalog_count": catalog.count,
                },
                result_ids=[],
                lease_until=self.clock() + timedelta(seconds=240),
            )
        )
        self.s.flush()
        return Work(
            identifier, parent_id, fp, query, scope.stamp, rows, routes, catalog.fingerprint, catalog.count
        )

    def expired(self, row: SemanticRun) -> bool:
        deadline = row.lease_until if row.lease_until.tzinfo else row.lease_until.replace(tzinfo=UTC)
        return self.clock() >= deadline

    def current(self, work: Work, guard: Callable[[Session], bool]) -> bool:
        """逐次许可重验即将使用的所有摘录；完整库摘要在选材、排名和重放时核对。

        此处重验在每次发送前和结果提交前执行；许可提交后的变更无法追回
        已发字节，但会抑制最终结果。数据库错误不当作权限失败吞掉。
        """
        row = self.store.get(work.id)
        require(
            row is not None
            and row.parent_id == work.parent_id
            and row.fingerprint == work.fingerprint
            and row.snapshot.get("catalog_count") == work.count
            and material(
                work.query, work.stamp, work.catalog, work.routes, [r["source_id"] for r in work.rows]
            )
            == work.fingerprint,
            "semantic_work_mismatch",
        )
        assert row is not None
        if row.status != "running" or self.expired(row):
            return False
        try:
            scope = ConfirmedScope(self.s, self.actor)
            # 初读到拿到本人锁之间，维护事务可能已经接管过期任务，或另一份
            # 回执已经提交。拿锁后重新读持久状态，不能用等锁前的快照发许可或发布。
            locked_run = self.store.get(work.id)
            if locked_run is None or locked_run.status != "running" or self.expired(locked_run):
                return False
            self.allowed()
            if not guard(self.s) or scope.stamp != work.stamp or self.routes() != work.routes:
                return False
            involved = work.rows + work.ranked
            ids = {r["source_id"] for r in involved}
            if len(work.ranked) > OUTBOUND_LIMIT or (
                work.routes[RERANK] is not None and len(ids) > OUTBOUND_LIMIT
            ):
                return False
            current = scope.read(list(ids))
            return all(current.get(r["source_id"]) == r for r in involved)
        except (WorkspaceError, ExecutionError):
            return False

    def charge_work(self, work: Work, stage: str, request: EmbeddingRequest | RerankRequest) -> CustomWork:
        return CustomWork(stage, work.id, stage, str(uuid5(UUID(work.id), stage)), work.fingerprint, request)

    @staticmethod
    def check_charge(work: Work, charge: CustomWork) -> None:
        """租约、命名空间及父尝试同时绑定；相同问题也不能交换两次尝试的费用。"""
        require(
            charge.stage in {EMBED, RERANK}
            and charge.kind == charge.stage
            and charge.task_id == work.id
            and charge.source_fingerprint == work.fingerprint
            and charge.lease_token == str(uuid5(UUID(work.id), charge.stage)),
            "semantic_work_mismatch",
        )

    def begin(
        self,
        work: Work,
        stage: str,
        request: EmbeddingRequest | RerankRequest,
        guard: Callable[[Session], bool],
    ) -> CustomWork:
        require(self.current(work, guard), "semantic_source_changed")
        # 请求只能由冻结快照构造；embedding精确绑定缺失窗口，rerank不能夹带额外材料。
        if stage == EMBED:
            require(request == embedding_request(work)[0], "semantic_work_mismatch")
        else:
            require(
                isinstance(request, RerankRequest)
                and request.query == work.query
                and stage == RERANK
                and work.routes[RERANK] is not None
                and request.limit == min(3, len(work.ranked))
                and request.candidates
                == tuple(
                    chunk(work, row["source_id"], row["title"] + "\n" + row["text"]) for row in work.ranked
                ),
                "semantic_work_mismatch",
            )
        charge = self.charge_work(work, stage, request)
        self.accounting.reserve_custom(charge)
        return charge

    def authorize(
        self, work: Work, charge: CustomWork, guard: Callable[[Session], bool]
    ) -> SendPermit | None:
        """在同一事务内绑定持久化原日及父租约；嵌入和重排各取自己的许可。"""
        self.check_charge(work, charge)
        if not self.current(work, guard):
            return None
        self.accounting.authorize_custom(charge)
        row = self.store.get(work.id)
        assert row is not None
        return SendPermit(self.accounting.charge(charge).quota_day, row.lease_until)

    def complete(
        self,
        work: Work,
        charge: CustomWork,
        usage: Usage | None,
        error: str | None,
        guard: Callable[[Session], bool],
    ) -> bool:
        """先结可靠费用，再判结果；未知保留原预留/暂停同单位，无自动补发。"""
        ChatAccess(self.s, self.actor).store.lock()
        self.check_charge(work, charge)
        row = self.store.get(work.id)
        require(row is not None and row.fingerprint == work.fingerprint, "semantic_work_mismatch")
        assert row is not None
        # 同一尝试跨嵌入和重排两个阶段；只看父任务是否 running 仍会让重复的
        # 嵌入失败回执覆盖已结算阶段，进而阻止重排。本人锁内只接收一次已许可
        # 阶段的回执；接管后的未知费用由原核对流程关闭，迟到回包无权改写结论。
        if row.status != "running":
            return False
        bill = self.accounting.charge(charge)
        if bill.state != "dispatched":
            return False
        current = self.current(work, guard)
        expected = bill.unit
        observed = None
        if usage is not None and usage.unit == expected:
            observed = (
                {"request_count": usage.amount}
                if expected == "request"
                else {"input_tokens": usage.amount, "output_tokens": 0}
            )
        state = self.accounting.finish_custom(charge, observed, error)
        if state == "review" or error or not current:
            row.status = "unknown" if state == "review" else "failed"
            row.error_code = error or (
                "semantic_usage_unknown" if state == "review" else "semantic_source_changed"
            )
            self.s.flush()
            return False
        return True

    def save_and_rank(
        self,
        work: Work,
        values: dict[str, tuple[float, ...]],
        query: tuple[float, ...],
        guard: Callable[[Session], bool],
    ) -> Work:
        """只写本次补建项，热缓存不重写。整库核验与排名失败一并回滚本批写入。"""
        require(self.current(work, guard), "semantic_source_changed")
        require(set(values) == {row["source_id"] for row in work.rows}, "semantic_work_mismatch")
        existing = {item.source_id: item for item in self.store.vectors(list(values))}
        for source in work.rows:
            vector = values[source["source_id"]]
            require(len(vector) == work.routes[EMBED]["dimensions"], "invalid_index_vector")
            normalized = unit_vector(vector)
            item = existing.get(source["source_id"])
            if item is None:
                item = MemoryVector(
                    tenant_id=self.actor.tenant_id, owner_id=self.actor.user_id, source_id=source["source_id"]
                )
                self.s.add(item)
            item.source_version, item.fingerprint = source["version"], source["fingerprint"]
            item.space, item.vector, item.updated_at = (
                digest(work.routes[EMBED]),
                list(normalized),
                self.clock(),
            )
            # Python 认为 True == 1.0、False == 0.0，但 JSON 类型不同。更新
            # 已存在的补建项时必须写回整列，否则 ORM 可能只更新元数据，留下
            # 损坏坐标，使本轮漏召回且下一问重复补建。热项不进入本循环。
            if item.source_id in existing:
                flag_modified(item, "vector")
            # 只随本轮已授权的补建写入；与 JSON 同事务提交或回滚。
            # 不满足无损条件时清空旧副本，避免跨模型空间沿用旧结果。
            item.packed = pack_vector(item.vector)
        self.s.flush()
        catalog = Catalog(ConfirmedScope(self.s, self.actor))
        ranked = MemoryIndex(self.store, work.routes[EMBED]).rank(
            catalog, query, set(values), work.routes[RERANK] is not None
        )
        require(catalog.fingerprint == work.catalog, "semantic_source_changed")
        return replace(work, ranked=ranked)

    def finish(
        self, work: Work, positions: list[int], guard: Callable[[Session], bool]
    ) -> list[dict[str, Any]] | None:
        if not self.current(work, guard):
            row = self.store.get(work.id)
            assert row is not None
            self.abort(row, "semantic_source_changed")
            return None
        require(
            len(positions) <= 3
            and len(set(positions)) == len(positions)
            and all(type(i) is int and 0 <= i < len(work.ranked) for i in positions),
            "invalid_semantic_ranking",
        )
        row = self.store.get(work.id)
        assert row is not None
        row.status, row.result_ids = "succeeded", [work.ranked[i]["source_id"] for i in positions]
        self.s.flush()
        return [work.ranked[i] for i in positions]

    def abort(self, row: SemanticRun, code: str) -> None:
        """维护/取消不要求新授权；持本人锁，统一锁全部池后逐阶段收尾。"""
        ChatAccess(self.s, self.actor).store.lock()
        # 传入对象可能是在锁外读到的。迟到的收尾和异常处理只可终止在途尝试，
        # 不能抹掉已成功的来源列表，也不能改写已由管理员核实的失败原因。
        latest = self.store.get(row.id)
        if latest is None or latest.status != "running":
            return
        row = latest
        self.accounting.lock_cleanup_pools()
        unknown = False
        for charge in self.accounting.store.charges(row.id):
            if charge.lease_token is not None:
                state = self.accounting.interrupt_custom(
                    CustomWork(charge.stage, row.id, charge.stage, charge.lease_token, row.fingerprint)
                )
                unknown |= state == "review"
        row.status, row.error_code, row.result_ids = "unknown" if unknown else "failed", code, []
        self.s.flush()
