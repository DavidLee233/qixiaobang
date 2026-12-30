"""跨模块唯一技能读取门面；控制面注册不会自动接入 Chat 或触发任何 MCP。

调用方持有已认证 Principal 与请求事务。返回普通字典便于冻结至 Chat 自有快照，
只输出受权版本正文。版本/设置重验仅证明当前可用，不代替既有身份与预算守卫。
"""

from typing import Any
from sqlalchemy.orm import Session
from app.core import Principal
from .application import Capabilities
from .domain import CapabilityError, require
from .infrastructure import Repository

__all__ = ["CapabilityAccess", "CapabilityError"]


class CapabilityAccess:
    def __init__(self, session: Session, actor: Principal):
        self.service = Capabilities(Repository(session, actor), actor)

    def resolve_skill(self, capability_id: str, revision: int) -> dict[str, Any]:
        """解析明确选择的发布版本；不回退其它版本或内置技能，不解释正文。"""
        require(
            isinstance(revision, int) and not isinstance(revision, bool) and revision >= 1,
            422,
            "capability_invalid",
            "技能版本无效",
        )
        return self.service.resolve_skill(capability_id, revision)

    def validate_skill(self, snapshot: dict[str, Any]) -> None:
        """重验服务器持有的快照；跨企业、设置代次变化和正文不一致均失败关闭。

        不将客户提交的任意快照作为授权输入。旧快照不得通过企业重新启用恢复，
        防止撤销后旧任务继续外发。先检查字段形状，避免畸形值变成 500。
        """
        require(
            isinstance(snapshot, dict)
            and isinstance(snapshot.get("capability_id"), str)
            and snapshot.get("tenant_id") == self.service.actor.tenant_id,
            409,
            "capability_snapshot_stale",
            "技能快照不属于当前企业或已失效",
        )
        current = self.resolve_skill(snapshot["capability_id"], snapshot.get("revision", 0))
        require(
            all(
                snapshot.get(key) == current[key]
                for key in (
                    "setting_version",
                    "revocation_version",
                    "content_hash",
                    "plain_prompt",
                    "author_id",
                    "published_at",
                )
            ),
            409,
            "capability_snapshot_stale",
            "技能快照已变化，请重新选择",
        )
