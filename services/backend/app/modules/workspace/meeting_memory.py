"""会议记忆的工作区公开来源端口：只读本人的有效转写，不执行提取或外发。

宿主任务由本模块仓储读取，执行结果/音频/原授权有效性只向 TaskExecution
公开门面查询，绝不访问执行或商务私表。本人→已有企业 scope 的锁前缀必须
早于账务锁；网络和音频磁盘 IO 均不在此发生。调用方拥有提交/回滚边界。
"""

import hashlib
import json
from typing import Any, Callable

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, SessionTransaction

from app.core import Principal
from app.identity import processing_identity_active
from app.modules.task_execution.public import ExecutionError, TaskExecution
from . import infrastructure, models as m
from .domain import WorkspaceError, require
from .infrastructure import Repository
from .public import ChatAccess, require_processing_allowed
from .task_execution_access import TaskExecutionAccess


class _MeetingRecallAccess(TaskExecutionAccess):
    """一次已确认记忆回读专用的工作区执行桥，不能用于提取、排队或执行。

    仅在 read 内临时记录已按本人、企业顺序取锁的事务。TaskExecution.get
    仍会调用原 capture 解析每段原音，并将完整指纹与执行时冻结的值比较。
    同意代次由本次 capture 现查，同时作为本次回读的输出，不接受外部传入。
    """

    def __init__(
        self, session: Session, actor: Principal, identity_check: Callable[[Session, Principal], bool]
    ):
        super().__init__(session, actor)
        self._identity_check = identity_check
        self._locked: SessionTransaction | None = None
        self._stamps: tuple[str, str] | None = None

    def lock(self) -> None:
        """已确认会议记忆只回读成果；不升级外层召回的企业共享锁。

        此私有桥也允许独立回读，因此仍按序完整取锁。普通会议提取、发布、
        撤回继续使用 TaskExecutionAccess 的排他路径，不复用此桥。
        """
        self.store.lock()
        infrastructure.lock_existing_company(self.session, self.actor.tenant_id, shared=True)

    def _capture_authorization(self, kind: str) -> str:
        """只在当前 get 内核对本人状态，合并原刷新、注销检查、同意和设置读取。

        三张表都以企业和本人唯一。以已持锁的个人作用域为基行，左连接兼容
        从未登记同意或偏好的旧用户。仅选必要列，绕开 Session 内陈旧实体；
        缺失作用域绝不能当作未登记同意。数据库故障原样交给外层事务回滚。
        """
        transaction = self.session.get_nested_transaction() or self.session.get_transaction()
        if (
            kind != "meeting"
            or transaction is None
            or transaction is not self._locked
            or not transaction.is_active
        ):
            raise ExecutionError("meeting_not_ready")
        self.session.flush()
        require(self._identity_active(self._identity_check), 403, "identity_inactive", "账号不可继续处理")
        scope = m.Scope
        consent, deletion, settings = m.Consent, m.DeletionRequest, m.WatchSettings
        statement = (
            select(consent.id, consent.version, consent.status, deletion.id, settings.id, settings.version)
            .select_from(scope)
            .where(scope.tenant_id == self.actor.tenant_id, scope.owner_id == self.actor.user_id)
        )
        for model in (consent, deletion, settings):
            statement = statement.outerjoin(
                model, and_(model.tenant_id == scope.tenant_id, model.owner_id == scope.owner_id)
            )
        current = self.session.execute(statement).one_or_none()
        if current is None:
            raise ExecutionError("not_found", 404)
        consent_id, version, status, deletion_id, settings_id, settings_version = current
        # 与 require_processing_allowed 和 ChatAccess.processing_stamp 保持一致。
        # 任何注销申请均阻断，撤回再同意会改变代次，关闭提取不撤销已确认事实。
        require(deletion_id is None, 409, "account_deleting", "账号正在注销")
        require(consent_id is None or status == "active", 403, "consent_withdrawn", "请先重新确认隐私同意")
        stamp = "legacy-unrecorded" if consent_id is None else f"{consent_id}:{version}:{status}"
        self._stamps = (stamp, "" if settings_id is None else f"meeting-v1:{settings_id}:{settings_version}")
        return stamp

    def read(self, identifier: str) -> tuple[dict[str, Any], dict[str, Any], str, str]:
        """一个锁前缀覆盖宿主、授权与执行读取；退出时无论成败都丢弃调用状态。"""
        # 即使调用方关闭自动刷新也先写出本事务变更，避免重读覆盖尚未刷出的删源。
        self.session.flush()
        self.lock()
        self._locked = self.session.get_nested_transaction() or self.session.get_transaction()
        try:
            # row 已限定企业、本人、任务 ID 并强制刷新，无须再用 store.get 查一遍。
            task = self.row(m.Task, identifier)
            require(
                task.kind == "meeting" and task.status != "deleted", 404, "not_found", "会议不存在或已删除"
            )
            view = TaskExecution(self.session, self.actor, self).get(identifier)
            # 无成果时 get 不会调用 capture，不能凭宿主缓存自行补出来源或授权。
            if self._stamps is None:
                raise WorkspaceError(409, "meeting_not_ready", "会议尚未完成或来源已失效，请刷新核对")
            return {"status": task.status, "version": task.version, "data": task.data}, view, *self._stamps
        finally:
            self._locked = None
            self._stamps = None


class MeetingMemoryAccess:
    """向候选模块提供瞬时快照，不保存全文、模型结论、授权副本或新消息。"""

    def __init__(
        self,
        session: Session,
        actor: Principal,
        identity_check: Callable[[Session, Principal], bool] = processing_identity_active,
    ):
        self.session, self.actor, self.identity_check = session, actor, identity_check
        self.store = Repository(session, actor.tenant_id, actor.user_id)
        self.access = TaskExecutionAccess(session, actor)

    def meeting(self, identifier: str) -> dict[str, Any]:
        """双权属重读宿主，跨人/跨企业/非会议/墓碑统一返回 not_found。

        GET 恢复只查此元数据，不创建候选、不要求重新处理原音或模型；实际候选
        是否仍有效由原来源快照核对，已撤回来源不返回任何事实正文。
        """
        self.access.lock()
        self.access.row(m.Task, identifier)
        row = self.store.get("Task", identifier)
        require(
            row["kind"] == "meeting" and row["status"] != "deleted",
            404,
            "not_found",
            "会议不存在或已删除",
        )
        return row

    def snapshot(self, identifier: str, *, for_recall: bool = False) -> dict[str, Any]:
        """冻结宿主/执行版本、完整有效成果及同意代次；仅取转写逐段正文。

        auto_extract 是自动入口偏好，不限制本人本次明确操作；memory_mode=off
        阻止创建、处理和确认，但不撤销已有确认记忆。设置版本进入候选冻结戳，
        关闭再开启不能重用旧提取授权。召回独立核验原会议、音频与原同意代次。
        纪要 sections/action_items 属于模型结论，不作为新的自述证据输入。
        """
        if for_recall:
            # 每次回读独立建桥。即使复用同一个 MeetingMemoryAccess 或 Session，
            # 也重新查宿主、授权、执行成果和原音，不从先前调用借用任何核验结果。
            row, view, authorization, settings_stamp = _MeetingRecallAccess(
                self.session, self.actor, self.identity_check
            ).read(identifier)
        else:
            # 提取和确认依旧使用原来的显式授权流程，保留设置开关和版本检查。
            row = self.meeting(identifier)
            self.access.refresh(m.Consent, m.DeletionRequest, m.WatchSettings)
            require(
                self.identity_check(self.session, self.actor), 403, "identity_inactive", "账号不可继续处理"
            )
            require_processing_allowed(self.session, self.actor)
            settings = self.store.rows("WatchSettings")
            require(
                bool(settings)
                and settings[0]["status"] == "active"
                and settings[0]["data"].get("memory_mode") in {"review", "automatic"},
                409,
                "memory_disabled",
                "记忆功能已关闭，请先明确开启记忆方式",
            )
            view = TaskExecution(self.session, self.actor, self.access).get(identifier)
            settings_stamp = f"meeting-v1:{settings[0]['id']}:{settings[0]['version']}"
        result = view.get("result")
        require(
            row["status"] == "succeeded"
            and view["kind"] == "meeting"
            and view["status"] == view["execution_status"] == "succeeded"
            and row["data"].get("execution_version") == view["execution_version"]
            and isinstance(result, dict)
            and row["data"].get("result") == result,
            409,
            "meeting_not_ready",
            "会议尚未完成或来源已失效，请刷新核对",
        )
        assert isinstance(result, dict)
        transcript = result.get("transcript")
        segments = transcript.get("segments") if isinstance(transcript, dict) else None
        require(
            result.get("schema") == "meeting.v1"
            and isinstance(segments, list)
            and bool(segments)
            and all(
                isinstance(segment, dict)
                and isinstance(segment.get("content"), str)
                and bool(segment["content"].strip())
                for segment in segments
            ),
            409,
            "meeting_transcript_required",
            "会议缺少有效原转写，不能从纪要结论提取记忆",
        )
        assert isinstance(segments, list)
        # 按成果中的原顺序以一个空格连接，保留段内字符；证据码点基于此确定性
        # 输入。全文不截断、不分段挑选；超既有提取上限时原管线返回 unsupported。
        content = " ".join(segment["content"] for segment in segments)
        material = [identifier, row["version"], view["execution_version"], result]
        digest = hashlib.sha256(
            json.dumps(material, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {
            "content": content,
            "source_version": row["version"],
            "execution_version": view["execution_version"],
            "source_digest": digest,
            "authorization": authorization
            if for_recall
            else ChatAccess(self.session, self.actor).processing_stamp(),
            "settings_stamp": settings_stamp,
            "mode": "review",
            "explicit_only": True,
        }
