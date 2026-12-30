"""workspace拥有的定时情报授权与宿主接线；不跨模块读取私有表。

公开查询由独立自动情报设置提供，本桥只给授权代次，不把企业档案、关注原文
或对话传给搜索。创建模型任务时仍走已有TaskFlow来源/预算/用途路由守卫。
"""

from sqlalchemy.orm import Session
from app.core import Principal
from app.identity import processing_identity_active
from app.modules.intelligence_auto.domain import AutoError
from app.modules.task_execution.domain import SourceRef, digest
from . import models as m
from .domain import WorkspaceError
from .infrastructure import IdentityAdapter, Repository
from .task_execution_access import TaskExecutionAccess


class IntelligenceAccess:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor
        self.bridge = TaskExecutionAccess(session, actor)
        self.store = Repository(session, actor.tenant_id, actor.user_id)

    def lock(self) -> None:
        self.bridge.lock()

    def editable(self) -> None:
        from .public import require_processing_allowed

        self.lock()
        self.bridge.refresh(m.Consent, m.DeletionRequest)
        if not processing_identity_active(self.session, self.actor):
            raise AutoError("identity_inactive", 403)
        try:
            require_processing_allowed(self.session, self.actor)
        except WorkspaceError as exc:
            raise AutoError(exc.code, exc.status) from None

    def scope(self) -> str:
        """本人同意/总开关/活动主题的稳定代次；DB异常不伪装授权失效。"""
        from .public import ChatAccess

        self.editable()
        self.bridge.refresh(m.WatchSettings, m.WatchTopic)
        settings, topics = self.store.rows("WatchSettings"), self.store.rows("WatchTopic", status="active")
        if (
            not settings
            or settings[0]["status"] != "active"
            or settings[0]["data"].get("enabled") is not True
            or not topics
        ):
            raise AutoError("intelligence_disabled")
        if len(topics) > 64:
            raise AutoError("invalid_watch_topics", 422)
        return digest(
            {
                "consent": ChatAccess(self.session, self.actor).processing_stamp(),
                "settings": [settings[0]["id"], settings[0]["version"]],
                "topics": sorted((topic["id"], topic["version"]) for topic in topics),
            }
        )

    def enqueue(self, title: str, key: str, sources: tuple[SourceRef, ...]) -> str:
        """证据与Task/执行意图共用外层事务，不直接调用模型或改费用事实。"""
        from .application import Workspace
        from .task_flow import TaskFlow

        workspace = Workspace(
            self.store,
            Repository(self.session, self.actor.tenant_id, ""),
            self.actor.role,
            IdentityAdapter(self.session, self.actor.user_id),
        )
        return str(
            TaskFlow(self.session, self.actor, workspace).create("intelligence", title, key, sources)["id"]
        )
