"""供问答等模块使用的唯一知识库门面；不传 ORM，也不允许调用方提供权属。

调用者先完成认证/RLS 上下文设置，传入同一 Session/Principal。本门面不提交，
不缓存正文。默认关键词检索；显式装配的本地基线只做 CPU 计算，注入提供方
必须走事务外三步流程。读取及引用核对须在执行外发的最近授权事务重做。
"""

from typing import Any
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.workspace.domain import WorkspaceError
from .application import Knowledge
from .configuration import local_retrieval
from .domain import KnowledgeError, require
from .infrastructure import Repository
from .retrieval import Candidate as Candidate
from .retrieval import RetrievalRanking as RetrievalRanking
from .retrieval import RetrievalSnapshot as RetrievalSnapshot
from .retrieval import VectorRetrieval as VectorRetrieval
from .local_vectors import LocalHashRetrieval as LocalHashRetrieval


class KnowledgeAccess:
    def __init__(self, session: Session, actor: Principal, *, retrieval: VectorRetrieval | None = None):
        self.session = session
        self.service = Knowledge(
            Repository(session, actor),
            actor.role,
            retrieval=retrieval if retrieval is not None else local_retrieval(),
            subject=(actor.tenant_id, actor.user_id),
        )

    def retrieve(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """默认兼容关键词；显式本地策略启用向量/重排，拒绝持锁调用任意提供方。"""
        return self.service.retrieve(query, limit)

    def prepare_retrieval(self, query: str, limit: int = 5) -> RetrievalSnapshot:
        """授权事务内取候选；调用方自行提交/回滚，不能把该快照返回客户端。"""
        return self.service.prepare_retrieval(query, limit)

    def rank_prepared(self, snapshot: RetrievalSnapshot) -> RetrievalRanking:
        """事务外计算端口。拒绝仍持当前 Session 事务时调用，禁止隐式 commit。

        调用者必须结束所有取样事务/守卫锁，也不得在其它 Session 持锁时调用。
        当前仅提供本地/合成装配；未来真实外发还需预算、用途授权和 worker 整合。
        失败不重试、不切供应商、不结账；快照与结果由调用者 finally 释放引用。
        """
        require(
            not self.session.in_transaction(), 409, "retrieval_transaction_open", "请结束授权事务后再计算检索"
        )
        self.service.check_snapshot(snapshot)
        assert self.service.retrieval is not None
        return self.service.retrieval.rank(snapshot)

    def finish_retrieval(
        self, snapshot: RetrievalSnapshot, ranking: RetrievalRanking
    ) -> list[dict[str, Any]]:
        """重新开启授权事务并核对来源，返回与旧 retrieve 完全相同的白名单字段。"""
        return self.service.finish_retrieval(snapshot, ranking)

    def validate_refs(self, refs: list[dict[str, Any]]) -> bool:
        """失去权限、来源失效或同意撤回返回 False；数据库故障不伪装成无来源。"""
        try:
            return self.service.validate_refs(refs)
        except (KnowledgeError, WorkspaceError):
            return False


def redact_private_account(session: Session, actor: Principal) -> int:
    """注销清理组合根专用：确认注销后，同事务只清理该主体的私有知识材料。"""
    repository = Repository(session, actor)
    return repository.redact_private()
