"""已确认记忆的有界向量召回桥，复用知识检索纯算法及共享提供方契约。

本模块属于workspace公开读取实现，不跨模块访问知识私表。SQL先过滤本人及
状态，工作区再核对有效期和真实来源。同步词项向量分批遍历有效历史，事务外
快照仍限最近24项。任意外部/合成提供方必须在事务外计算，完成后逐条重读来源。
不写向量缓存、任务、账本或正文；远端生产执行仍须由受管worker另行领取预算、
提交每次发送许可并记录可靠用量，不能直接把本读取桥当作收费执行授权。
"""

from dataclasses import dataclass, field
import os
from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.knowledge.public import (
    Candidate,
    LocalHashRetrieval,
    RetrievalRanking,
    RetrievalSnapshot,
    VectorRetrieval,
)
from .decision_context import MAX_CANDIDATES, DecisionContextAccess, _terms
from .domain import require
from .public import ChatAccess


def local_memory_strategy() -> LocalHashRetrieval | None:
    """默认保持关键词行为；非法模式明确阻塞，不能静默装配远端服务。

    此非秘密配置只支持固定CPU基线，不读取Key、主机或真实调用开关。每次
    构造新策略，无全局跨用户向量/正文缓存；环境变更不会改变旧快照策略。
    """
    mode = os.environ.get("QXB_MEMORY_RETRIEVAL_MODE", "keyword")
    require(
        mode in {"keyword", "local_vector"},
        503,
        "invalid_memory_retrieval_mode",
        "记忆检索模式须为 keyword 或 local_vector",
    )
    return LocalHashRetrieval(candidate_limit=MAX_CANDIDATES) if mode == "local_vector" else None


@dataclass(frozen=True)
class MemoryRetrievalSnapshot:
    """同一主体、同一策略和同意代次的瞬时材料；禁止序列化到客户端或队列。

    Candidate只是通用排名算法的值对象；最终引用始终由workspace重新生成，
    不使用算法的knowledge引用投影。对象repr不含原文或候选，结束后释放即可。
    """

    ranking: RetrievalSnapshot = field(repr=False)
    processing_stamp: str = field(repr=False)


class MemoryRecall:
    """授权取样→事务外排名→当前来源重验，事务由调用方掌握。

    共享算法只决定候选下标，不拥有权属和资料。外部失败不转成最近记忆、
    关键词结果或另一厂商；用量随Ranking返回，未知仍为None，不自行结账。
    """

    def __init__(self, session: Session, actor: Principal, strategy: VectorRetrieval):
        self.session, self.actor, self.strategy = session, actor, strategy
        # 本地排名可能嵌套在问答证据读取内。这里只验源，不发布企业档案，
        # 保持外层企业共享锁模式；本人锁及下一事务重新验权的规则不变。
        self.context = DecisionContextAccess(session, actor, shared_company=True)
        self.access = ChatAccess(session, actor)

    def prepare(self, query: str, limit: int = 3) -> MemoryRetrievalSnapshot:
        """守卫事务取最多24条本人有效确认事实，不按关键词预筛同义候选。

        窗口按最近更新及ID稳定排序。候选、停用/过期/删源/未确认记忆排除；
        不足不读取其他主体或历史版本补足。输入限2000字，标点查询不取样。
        """
        require(type(query) is str and 0 < len(query) <= 2000, 422, "invalid_query", "查询须为1至2000字")
        require(type(limit) is int and 1 <= limit <= 3, 422, "invalid_limit", "每次最多召回3条记忆")
        self.context.guard()
        rows = self.context.repository.memories([], candidate_window=True) if _terms(query) else []
        candidates = []
        for row in rows:
            if (value := self.context._memory(row)) is not None:
                candidates.append(Candidate.from_row(value))
                if len(candidates) == min(MAX_CANDIDATES, self.strategy.candidate_limit):
                    break
        return self._snapshot(query, candidates, limit, self.access.processing_stamp())

    def _snapshot(
        self, query: str, candidates: list[Candidate], limit: int, stamp: str
    ) -> MemoryRetrievalSnapshot:
        """冻结单批候选，跨批沿用首次守卫后的同意代次，不能在中途刷新授权。"""
        return MemoryRetrievalSnapshot(
            RetrievalSnapshot(
                self.actor.tenant_id,
                self.actor.user_id,
                query,
                tuple(candidates),
                self.strategy.spec,
                self.strategy.binding,
                limit,
            ),
            stamp,
        )

    def _check(self, snapshot: MemoryRetrievalSnapshot) -> None:
        ranking = snapshot.ranking
        require(
            (ranking.tenant_id, ranking.user_id) == (self.actor.tenant_id, self.actor.user_id)
            and ranking.spec == self.strategy.spec
            and ranking.binding == self.strategy.binding
            # 冻结dataclass只是内部值对象，不是无法篡改的授权凭证。完成入口也
            # 要复核公开上限，不能因replace(limit=4)扩大原来最多三条的约束。
            and type(ranking.limit) is int
            and 1 <= ranking.limit <= 3
            and type(ranking.query) is str
            and 0 < len(ranking.query) <= 2000
            and len(ranking.candidates) <= min(MAX_CANDIDATES, self.strategy.candidate_limit),
            409,
            "memory_retrieval_snapshot_mismatch",
            "记忆检索快照与当前主体或策略不一致",
        )

    def rank(self, snapshot: MemoryRetrievalSnapshot) -> RetrievalRanking:
        """任意注入提供方只可在当前会话事务关闭后运行；不隐式提交调用方写入。

        这是内部策略端口，不是发送许可。未来受管外发还须在真正调用前重验
        全候选、独立路由及预算；本方法不加载任何凭据或默认远端客户端。
        """
        require(
            not self.session.in_transaction(),
            409,
            "memory_retrieval_transaction_open",
            "请结束授权事务后再计算记忆检索",
        )
        self._check(snapshot)
        return self.strategy.rank(snapshot.ranking)

    def _selected(self, snapshot: MemoryRetrievalSnapshot, ranking: RetrievalRanking) -> list[Candidate]:
        """每次合并前校验票据和下标，排名只能选取当前批的原始候选。"""
        self._check(snapshot)
        original = snapshot.ranking
        require(
            ranking.ticket == original.ticket
            and len(ranking.positions) <= original.limit
            and len(set(ranking.positions)) == len(ranking.positions)
            and all(type(i) is int and 0 <= i < len(original.candidates) for i in ranking.positions),
            502,
            "invalid_memory_ranking",
            "记忆检索排名不符合当前候选范围",
        )
        return [original.candidates[position] for position in ranking.positions]

    def finish(self, snapshot: MemoryRetrievalSnapshot, ranking: RetrievalRanking) -> list[dict[str, Any]]:
        """重新加守卫，逐条比对真实原文/元数据及同意代次后返回最多三条。

        任一选中来源变更即整批为空，绝不用旧快照回填；同版本篡改正文、
        来源消息改动和撤回后重新同意也会失效。错误排名为显式错误，不伪造空成功。
        """
        selected = self._selected(snapshot, ranking)
        self.context.guard()
        if snapshot.processing_stamp != self.access.processing_stamp():
            return []
        output = []
        for candidate in selected:
            rows = self.context.repository.memories([], candidate.source_id)
            current = self.context._memory(rows[0]) if rows else None
            if current is None or any(
                current[key] != getattr(candidate, key) for key in candidate.__dataclass_fields__
            ):
                return []
            output.append(current)
        return output

    def retrieve_local(self, query: str) -> list[dict[str, Any]]:
        """仅内置 CPU 策略可在本人锁内分批排名，调用方负责事务结束和异常回滚。

        内置余弦与可选词面重排的分数只取决于问题和单条候选。任何一批落在
        第四名及以后的记录都已有三条更优记录，后续批次无需再比较它。保留的
        三条放在新候选之前，词面和余弦都相同时仍按原更新时间和 ID 顺序取舍。
        该性质不适用于任意外部模型，不能把此合并逻辑用于事务外排名。
        """
        require(
            VectorRetrieval.supports_sync(self.strategy),
            409,
            "memory_retrieval_requires_detached",
            "此记忆检索策略须在事务外计算",
        )
        require(type(query) is str and 0 < len(query) <= 2000, 422, "invalid_query", "查询须为1至2000字")
        batch_size = min(MAX_CANDIDATES, self.strategy.candidate_limit)
        if batch_size <= 3:
            # 极小的事务外窗口放不下前三名和下一位挑战者。仅为本次同步计算
            # 构造同维度、同重排配置的内置策略，保留原实例的窗口和快照绑定。
            local = LocalHashRetrieval(
                dimensions=self.strategy.spec.dimensions,
                candidate_limit=MAX_CANDIDATES,
                rerank=self.strategy.rerank is not None,
            )
            return MemoryRecall(self.session, self.actor, local).retrieve_local(query)

        self.context.guard()
        stamp = self.access.processing_stamp()
        candidates: list[Candidate] = []
        if _terms(query):
            for page in self.context.repository.memory_pages([]):
                for row in page:
                    view = self.context._memory(row)
                    if view is None:
                        continue
                    if len(candidates) == batch_size:
                        batch = self._snapshot(query, candidates, 3, stamp)
                        candidates = self._selected(batch, self.strategy.rank(batch.ranking))
                    candidates.append(Candidate.from_row(view))

        # 只对最终入选的至多三条按 ID 重读，手工记忆不会按历史条数逐条发 SQL。
        snapshot = self._snapshot(query, candidates, 3, stamp)
        return self.finish(snapshot, self.strategy.rank(snapshot.ranking))
