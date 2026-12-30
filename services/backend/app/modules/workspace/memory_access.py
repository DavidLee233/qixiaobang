"""工作区拥有的候选记忆公开门面；外部模块不得直接访问工作区私表。

所有操作限定企业和本人；先取本人 scope 再检查当前同意、设置、来源。
锁持续到调用者事务结束；受管模型先取得本人→已有企业 scope 的统一锁前缀，
不读取企业档案、不联网、不提交。来源正文仅作为本地临时变量，不复制进任务。
Memory 和 Revision 仍由 Workspace.save_memory 写。
"""

from typing import Any, Callable
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import models as m
from app.core import Principal
from app.identity import processing_identity_active
from .application import Workspace
from .domain import WorkspaceError
from .infrastructure import Repository, IdentityAdapter
from .public import ChatAccess, require_processing_allowed
from app.modules.memory_candidates.sources import meeting_id
import hashlib
import json


def source_digest(row: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            [row["conversation_id"], row["version"], row["data"]], ensure_ascii=False, sort_keys=True
        ).encode("utf-8")
    ).hexdigest()


class MemoryAccess:
    """可供候选模块依赖的最小工作区能力；测试可注入身份端口替身。"""

    def __init__(
        self,
        session: Session,
        actor: Principal,
        identity_check: Callable[[Session, Principal], bool] = processing_identity_active,
    ):
        self.session, self.actor, self.identity_check = session, actor, identity_check
        self.store = Repository(session, actor.tenant_id, actor.user_id)
        self.workspace = Workspace(
            self.store,
            Repository(session, actor.tenant_id, ""),
            actor.role,
            IdentityAdapter(session, actor.user_id),
        )

    def lock(self) -> None:
        """统一取得本人→已有企业锁前缀；不以已撤回主体重新授权提取。

        受管模型 finalize 在账务之后重验会议来源，执行公开门面需要企业锁。
        因此在任何账务操作之前锁齐前缀，避免会议来源引入反序取锁。
        """
        from .task_execution_access import TaskExecutionAccess

        TaskExecutionAccess(self.session, self.actor).lock()

    def _refresh(self, *models: Any, resource_id: str | None = None) -> None:
        """先 flush 本事务合法变更，再重读本人行；不吞数据库错误，不提交。"""
        self.session.flush()
        for model in models:
            statement = select(model).where(
                model.tenant_id == self.actor.tenant_id, model.owner_id == self.actor.user_id
            )
            if resource_id is not None:
                statement = statement.where(model.id == resource_id)
            list(self.session.scalars(statement.execution_options(populate_existing=True)))

    def snapshot(self, message_id: str) -> dict[str, Any] | None:
        """返回当前授权下本人 user 消息或明确授权的会议转写快照。

        设置版本也进入冻结代次，关闭再开启不能复活旧排队任务。撤回再同意同理。
        失效返回 None，数据库故障原样传播。来源标识不是权属证明，消息/会议均
        核对企业、本人及原来源；会议显式入口标记阻止消息自动钩子隐式排队。
        """
        identifier = meeting_id(message_id)
        if identifier is not None:
            from .meeting_memory import MeetingMemoryAccess
            from app.modules.task_execution.public import ExecutionError

            try:
                return MeetingMemoryAccess(self.session, self.actor, self.identity_check).snapshot(identifier)
            except (WorkspaceError, ExecutionError):
                # 只有业务拒绝代表来源失效；数据库/存储错误保持原样传播并回滚。
                return None
        self.store.lock()
        self._refresh(m.Consent, m.WatchSettings, m.DeletionRequest)
        if not self.identity_check(self.session, self.actor):
            return None
        try:
            require_processing_allowed(self.session, self.actor)
            settings = self.workspace.watch_settings()
            data = settings["data"]
            if (
                settings.get("status", "active") != "active"
                or not data.get("auto_extract")
                or data.get("memory_mode") not in ("review", "automatic")
            ):
                return None
            self._refresh(m.Message, resource_id=message_id)
            message = self.store.get("Message", message_id)
            self._refresh(m.Conversation, resource_id=message["conversation_id"])
            self.workspace.conversation(message["conversation_id"])
            if message["status"] != "active" or message["data"].get("role") != "user":
                return None
            content = message["data"].get("content")
            if not isinstance(content, str):
                return None
            return {
                "content": content,
                "source_version": message["version"],
                "source_digest": source_digest(message),
                "authorization": ChatAccess(self.session, self.actor).processing_stamp(),
                "settings_stamp": f"{settings['id']}:{settings['version']}",
                "mode": data["memory_mode"],
            }
        except WorkspaceError as error:
            if error.code in ("not_found", "consent_withdrawn", "account_deleting"):
                return None
            raise

    def memories(self) -> list[dict[str, Any]]:
        """包含 deleted tombstone；编辑前的已删除版本也必须抑制同事实复活。"""
        self._refresh(m.Memory, m.Revision)
        rows = self.store.rows("Memory")
        deleted = [
            {"status": "deleted", "data": row["data"]["snapshot"]}
            for row in self.store.rows("Revision", resource_type="Memory")
            if row["data"].get("resource_status") == "deleted"
        ]
        return rows + deleted

    def save(self, fact: dict[str, Any], message_id: str, version: int, digest: str) -> str:
        """仅创建新记忆；绝不修改现有记忆。来源版本供召回门面复核。"""
        identifier = meeting_id(message_id)
        if identifier is not None:
            from .domain import require
            from .meeting_memory import MeetingMemoryAccess

            snapshot = MeetingMemoryAccess(self.session, self.actor, self.identity_check).snapshot(identifier)
            require(
                snapshot["source_version"] == version and snapshot["source_digest"] == digest,
                409,
                "candidate_stale",
                "会议来源已变化，请重新核对",
            )
            # 确认后冻结真正会议来源及同意代次。关闭自动提取不会撤销确认；但
            # 会议/执行/有效成果/音频/原同意任一变化都必须立即阻止派生召回。
            row = self.workspace.save_memory(
                {
                    "category": fact["category"],
                    "key": fact["field"],
                    "value": fact["value"],
                    "valid_until": fact["valid_until"],
                    "confirmed": True,
                    "candidate_provenance": {
                        "source_kind": "meeting",
                        "source_version": version,
                        "source_digest": digest,
                        "execution_version": snapshot["execution_version"],
                        "authorization": snapshot["authorization"],
                        "schema_version": fact["schema_version"],
                        "extractor_version": fact["extractor_version"],
                        "start": fact["start"],
                        "end": fact["end"],
                    },
                },
                "active",
                source_meeting_id=identifier,
            )
            return str(row["id"])
        row = self.workspace.save_memory(
            {
                "category": fact["category"],
                "key": fact["field"],
                "value": fact["value"],
                "valid_until": fact["valid_until"],
                "source_message_id": message_id,
                "confirmed": True,
                "candidate_provenance": {
                    "source_version": version,
                    "source_digest": digest,
                    "schema_version": fact["schema_version"],
                    "extractor_version": fact["extractor_version"],
                    "start": fact["start"],
                    "end": fact["end"],
                },
            },
            "active",
        )
        return str(row["id"])

    def validate_memory(self, row: dict[str, Any]) -> bool:
        """供决策门面集成：候选激活后来源修改/删除也必须阻止召回。

        不要求当前 auto_extract 开启：关闭提取不撤销已确认记忆。消息核对状态、
        角色、版本及全文摘要；会议经公开执行门面核对原音、成果、执行及同意
        代次。旧手工记忆维持既有来源规则，由调用方继续验证。
        """
        provenance = row.get("data", {}).get("candidate_provenance")
        source = row.get("data", {}).get("source", {})
        if not isinstance(source, dict):
            return False
        if source.get("kind") == "meeting":
            from .meeting_memory import MeetingMemoryAccess
            from app.modules.task_execution.public import ExecutionError

            if not isinstance(provenance, dict) or provenance.get("source_kind") != "meeting":
                return False
            try:
                snapshot = MeetingMemoryAccess(self.session, self.actor, self.identity_check).snapshot(
                    source["id"], for_recall=True
                )
                return all(
                    snapshot[key] == provenance.get(key)
                    for key in ("source_version", "execution_version", "source_digest", "authorization")
                )
            except (WorkspaceError, ExecutionError, KeyError, TypeError):
                return False
        if not provenance:
            return True
        if isinstance(provenance, dict) and provenance.get("source_kind") == "meeting":
            return False  # 不能通过篡改来源类型把会议的校验降级为普通消息或手工来源。
        try:
            self._refresh(m.Message, resource_id=row["data"]["source"]["id"])
            source = self.store.get("Message", row["data"]["source"]["id"])
            self._refresh(m.Conversation, resource_id=source["conversation_id"])
            self.workspace.conversation(source["conversation_id"])
            return bool(
                source["status"] == "active"
                and source["data"].get("role") == "user"
                and source["version"] == provenance["source_version"]
                and source_digest(source) == provenance["source_digest"]
            )
        except (WorkspaceError, KeyError, TypeError):
            return False

    def validate_reference(self, memory_id: str) -> bool:
        """决策层按 ID 验证本人记忆，不向其它模块暴露工作区 ORM 或正文。

        调用者已走 DecisionContextAccess.guard，本方法保持同一个本人锁。
        只检查候选额外来源约束；有效期、普通记忆来源与引用指纹仍由原门面校验。
        """
        self._refresh(m.Memory, resource_id=memory_id)
        try:
            row = self.store.get("Memory", memory_id)
        except WorkspaceError as error:
            if error.code == "not_found":
                return False
            raise
        return row["status"] == "active" and self.validate_memory(row)
