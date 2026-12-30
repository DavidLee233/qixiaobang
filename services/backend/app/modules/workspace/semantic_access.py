"""工作区持有确认记忆的读取权限，向检索用例提供有界数据页和精确回读。

门面只能在调用者当前事务内使用。先锁本人及已有企业作用域，再复核处理
同意；向量的存在绝不构成读权限。所有路径复用决策侧真实来源/有效期校验。
"""

from collections.abc import Iterator, Sequence
from typing import Any
from sqlalchemy.orm import Session
from app.core import Principal
from .decision_context import DecisionContextAccess, _terms
from .domain import WorkspaceError
from .infrastructure import processing_epoch


class ConfirmedScope:
    def __init__(self, session: Session, actor: Principal):
        # 召回和派生索引维护只写本人数据。每个短事务都重取本人排他锁并重验
        # 授权，企业父行只读，跨事务不借用前一段的锁、快照或授权结论。
        self.context = DecisionContextAccess(session, actor, shared_company=True)
        self.stamp = self.context.guard()
        self._epoch = processing_epoch(session)

    def _require_current(self) -> None:
        """锁和事务仍由仓储验证；这里只阻止调用方自己改变授权后续用旧快照。"""
        if self._epoch is not processing_epoch(self.context.session):
            raise WorkspaceError(409, "memory_scope_expired", "授权已变更，请重新获取授权")

    def pages(self, *, compact: bool = True) -> Iterator[list[dict[str, Any]]]:
        """按仓储原页验源并保持摘要顺序，失效页不终止后续扫描。

        同页的消息和会话只联查一次。会议核验字段由本次受锁游标有界复用，
        每条仍独立比对来源、授权与时效。新扫描重新走门面，索引不授予访问权。
        """
        self._require_current()
        for batch in self.context.repository.memory_pages([], compact=compact):
            valid = list(self.context._memory_views(batch))
            if valid:
                with self.context.repository.suspend_scan(batch):
                    yield valid
                # 恢复暂停的游标前核对，已预取到驱动缓冲区的下一页也不返回。
                self._require_current()

    def read(self, identifiers: Sequence[str]) -> dict[str, dict[str, Any]]:
        """按有界 ID 批次重新装配，不允许索引中的外来或过期记录替换原件。

        发送前、发布前及定期清理均调用此方法；缺失条目由调用方按用途处理。
        不在此处查询历史版本，也不对无权记录泄露具体失败原因。
        """
        # 即使当前仍有扫描游标，也从数据库重新装配这一批。仓储同时使暂停
        # 游标的会议核验字段失效，恢复扫描时也不沿用回读前的授权。
        self._require_current()
        batch = self.context.repository.memory_batch(identifiers)
        return {view["source_id"]: view for view in self.context._memory_views(batch)}


def query_terms(query: str) -> tuple[str, ...]:
    """沿用本地决策问题分词，仅决定缺失向量的补建先后，不代替余弦排名。"""
    return tuple(_terms(query))
