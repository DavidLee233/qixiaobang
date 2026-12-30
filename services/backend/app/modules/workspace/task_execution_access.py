"""workspace 拥有的实际任务执行桥；公开出口由 workspace.public 提供。

本桥读写本模块私有消息、会话、同意、情报设置和既有 Task；执行器只依赖
TaskAccess，不跨模块读表。所有操作使用调用方的 Session/认证 Principal，
不提交、不联网，不读取文件路径或部署凭据。报告优先接通本人明确输入的
消息；会议音频通过 commerce 公开门面核对本人就绪 WAV 的元数据与已持久的可信
时长，初次未探测保持None。真实文件检查由worker事务外预检完成，本桥不读取
文件；不把 PDF 端口冒充音频，也不接受客户端声称的时长。
"""

from datetime import UTC, datetime
from typing import Any, Callable
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from app.identity import processing_identity_active
from app.modules.task_execution.domain import ExecutionError, Snapshot, Source, SourceRef, digest, require
from . import infrastructure, models as m
from .domain import WorkspaceError
from .infrastructure import Repository


class TaskExecutionAccess:
    """受信主会可直接作为 worker access_factory 传入的具体实现。

    固定本人→已有企业共享scope锁序，在执行/账务仓储之前取得这个前缀。
    即使本次没选档案也不反序取锁；不创建共享scope、不因清理路径要求同意。
    publish 不复用处理同意守卫，让已撤回/注销任务仍可记录停止及未知用量。
    """

    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor
        self.store = Repository(session, actor.tenant_id, actor.user_id)

    def lock(self) -> None:
        """先本人再已有企业锁；撤回后仍可清理，不重新授权。

        finalize先收计量再验来源，因此公司锁必须在执行/commerce访问前取得，
        不能到capture反向补锁。这里只查询workspace拥有的既有共享scope。
        """
        self.store.lock()
        infrastructure.lock_existing_company(self.session, self.actor.tenant_id)

    def refresh(self, *models: Any) -> None:
        """先 flush 本事务变更再重读授权小表，避免 ORM identity map 持有旧状态。"""
        self.session.flush()
        for model in models:
            list(
                self.session.scalars(
                    select(model)
                    .where(
                        model.tenant_id == self.actor.tenant_id,
                        model.owner_id == self.actor.user_id,
                    )
                    .execution_options(populate_existing=True)
                )
            )

    def row(self, model: Any, resource_id: str) -> Any:
        """按 ID 双权属查询并强制刷新；跨租户和不存在统一 not_found。"""
        row = self.session.scalar(
            select(model)
            .where(
                model.id == resource_id,
                model.tenant_id == self.actor.tenant_id,
                model.owner_id == self.actor.user_id,
            )
            .execution_options(populate_existing=True)
        )
        require(row is not None, "not_found", 404)
        return row

    @staticmethod
    def time(value: datetime) -> datetime:
        # PG 返回有时区时间；SQLite 合成测试会丢失时区，仅将持久 UTC 恢复为 UTC。
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value

    def _identity_active(self, additional: Callable[[Session, Principal], bool] | None = None) -> bool:
        """当前验源必须通过执行桥的身份检查；注入的附加条件只能收紧权限。

        默认情况下工作区与执行桥引用同一个身份函数，只调用一次。两个函数
        不同时按原顺序核验，任一拒绝即停止，不保存身份结果供下一次读取使用。
        """
        if additional is not None and additional is not processing_identity_active:
            if not additional(self.session, self.actor):
                return False
        return processing_identity_active(self.session, self.actor)

    def _capture_authorization(self, kind: str) -> str:
        """通用任务每次重新取锁、检查主体与处理同意，并返回参与来源指纹的同意代次。

        会议记忆只读桥在同一次公开 get 调用内已有锁前缀，可合并读取授权小表。
        把这一处与下方来源解析分开，保证所有入口仍使用相同的原音验源与指纹规则。
        调用方不能通过 capture 参数传入授权结果，也不能指示执行器跳过权限检查。
        """
        from .public import ChatAccess, require_processing_allowed

        self.lock()
        self.refresh(m.Consent, m.DeletionRequest)
        require(self._identity_active(), "identity_inactive", 403)
        try:
            require_processing_allowed(self.session, self.actor)
            return ChatAccess(self.session, self.actor).processing_stamp()
        except WorkspaceError as exc:
            raise ExecutionError(exc.code, exc.status) from None

    def capture(self, kind: str, sources: tuple[SourceRef, ...]) -> Snapshot:
        """取得仍授权的确切来源；同意/主题版本进入指纹，关闭再开启不复活任务。

        消息必须为活动会话中的本人 user 输入；assistant 派生回答需要所属 chat
        门面验证原证据，当前不直接读取以免洗掉其来源删除保护。不接受任意网页、
        公司草稿、未知文件类型，失败为固定错误码，数据库错误继续向上传播。
        """
        consent_stamp = self._capture_authorization(kind)
        policy: dict[str, Any] = {"bridge": "workspace-task-execution.v1"}
        watch_topics: tuple[str, ...] = ()
        from app.modules.task_execution.intelligence import Context

        context: tuple[Context, ...] = ()
        change_rule = "legacy"
        if kind == "intelligence":
            self.refresh(m.WatchSettings, m.WatchTopic)
            settings = self.store.rows("WatchSettings")
            topics = self.store.rows("WatchTopic", status="active")
            require(
                bool(settings)
                and settings[0]["status"] == "active"
                and settings[0]["data"].get("enabled") is True
                and bool(topics),
                "intelligence_disabled",
            )
            policy["watch"] = {
                "id": settings[0]["id"],
                "version": settings[0]["version"],
                "topics": [(topic["id"], topic["version"]) for topic in topics],
            }
            watch_topics = tuple(topic["data"]["text"] for topic in topics)
            # 公开词确认不授权私有背景。缺省不召回，保持旧任务指纹兼容；只
            # 使用既有门面的已发布经营字段和本人有效确认记忆，不读草稿/候选。
            association = settings[0]["data"].get("association", {})
            change_rule = association.get("change_rule", "legacy")
            require(
                isinstance(change_rule, str) and change_rule in {"legacy", "evidence-v1", "baseline-v1"},
                "invalid_change_rule",
                422,
            )
            if association.get("use_company_profile") is True or association.get("use_memories") is True:
                from .decision_context import DecisionContextAccess

                try:
                    values = DecisionContextAccess(self.session, self.actor).retrieve(
                        " ".join(watch_topics),
                        use_company_profile=association.get("use_company_profile") is True,
                        use_memories=association.get("use_memories") is True,
                    )
                except WorkspaceError as exc:
                    raise ExecutionError(exc.code, exc.status) from None
                context = tuple(Context(**value) for value in values)
        require(kind in {"report", "intelligence", "meeting", "voice"}, "invalid_kind", 422)
        resolved: list[Source] = []
        for ref in sources:
            if kind == "intelligence" and ref.kind == "web":
                # 只从自动情报公开门面取本人已提交的不可变证据，不访问任意URL。
                # 总开关/主题/同意与周期配置分别重验，重新保存配置不能复活旧来源。
                from app.modules.intelligence_auto.public import Automation, AutoError

                try:
                    evidence = Automation(self.session, self.actor).source(ref)
                except AutoError as exc:
                    raise ExecutionError(exc.code, exc.status) from None
                resolved.append(
                    Source(
                        ref,
                        evidence.title,
                        evidence.content,
                        evidence.published_at,
                        f"web:{evidence.id}",
                        url=evidence.url,
                        fetched_at=evidence.fetched_at,
                    )
                )
                continue
            if kind in {"meeting", "voice"}:
                from app.modules.commerce.public import MeetingAudio
                from app.modules.commerce.domain import CommerceError

                require(ref.kind == "audio" and ref.version == 1, "invalid_audio", 422)
                try:
                    item = MeetingAudio(self.session, self.actor).reference(ref.id)
                except CommerceError as exc:
                    raise ExecutionError(exc.code, exc.status) from None
                resolved.append(
                    Source(
                        ref,
                        item["title"],
                        "",
                        self.time(item["created_at"]),
                        f"audio:{ref.id}",
                        audio=item["ref"],
                        duration_ms=item["duration_ms"],
                    )
                )
                continue
            require(ref.kind == "message", "unsupported_source_kind", 422)
            row = self.row(m.Message, ref.id)
            require(row.status == "active", "source_deleted")
            require(row.version == ref.version, "source_version_changed")
            require(row.data.get("role") == "user", "derived_message_source_unavailable")
            conversation = self.row(m.Conversation, row.conversation_id)
            require(conversation.status == "active", "source_deleted")
            require(isinstance(row.data.get("content"), str), "invalid_source", 422)
            resolved.append(
                Source(
                    ref,
                    str(conversation.data.get("title", "")),
                    row.data["content"],
                    self.time(row.updated_at),
                    f"conversation:{conversation.id}/message:{row.id}",
                )
            )
        snapshot = Snapshot(
            consent_stamp, digest(policy), tuple(resolved), watch_topics, context, change_rule
        )
        snapshot.validate_for(kind, sources)
        return snapshot

    def publish(self, task_id: str, view: dict[str, Any]) -> None:
        """将真实执行态同事务回写原 Task；不新建任务、不写任意他人资源。

        只合并固定业务白名单，宿主版本独立递增。外发后的 unknown 投影 blocked，
        保存 execution_status/retry_allowed，防止旧客户端把它当普通可重试阻塞。
        任何回写失败必须让外层事务回滚；不能捕获后只提交本模块终态。
        """
        self.lock()
        row = self.row(m.Task, task_id)
        require(
            row.id == view.get("id")
            and row.kind == view.get("kind")
            and row.data.get("title") == view.get("title"),
            "host_task_conflict",
        )
        require(
            view.get("status") in {"blocked", "queued", "running", "succeeded", "failed", "cancelled"},
            "invalid_status",
            422,
        )
        # 宿主先停止/删除而执行器尚未同步时，不能用迟到 queued/running/succeeded
        # 覆盖停止事实。正常主接线应同时调用 execution.cancel/purge；此检查兜底。
        require(
            not (
                row.status in {"cancel_requested", "cancelled", "deleted"}
                and view["status"] in {"queued", "running", "succeeded"}
            ),
            "host_task_stopped",
        )
        allowed = {
            "title",
            "attempt",
            "blocked_reason",
            "result",
            "execution_status",
            "execution_version",
            "stage",
            "retry_allowed",
            "usage_state",
            "audio_segment_count",
            "report_progress",
        }
        values = {key: view[key] for key in allowed if key in view}
        previous = dict(row.data)
        if row.kind == "report":
            # 进度来自当前私有检查点/完整成果，清理后不得从宿主旧缓存复活。
            previous.pop("report_progress", None)
        if row.status == "deleted":
            # 已删除资料只允许账务/执行版本继续收口。管理员核对用量和迟到的
            # 清理不应恢复列表、标题、转写或正文；否则 close_usage 的 failed/
            # blocked 投影会把墓碑重新变为可见任务。保留 deleted 状态并只合并
            # 最小事实，不抛业务错误阻断可靠费用结案；与执行 CAS 同事务提交。
            self.store.change(
                "Task",
                task_id,
                row.version,
                {
                    **previous,
                    "execution_version": view["execution_version"],
                    "usage_state": view["usage_state"],
                    "result": None,
                    "retry_allowed": False,
                },
                "deleted",
            )
            return
        try:
            self.store.change("Task", task_id, row.version, {**previous, **values}, view["status"])
        except WorkspaceError as exc:
            raise ExecutionError(exc.code, exc.status) from None
        if row.kind == "intelligence":
            self.publish_intelligence_notification(task_id, view)

    def publish_intelligence_notification(self, task_id: str, view: dict[str, Any]) -> None:
        """与成果、事件去重及用量结算共用事务，一任务最多一条通用站内提醒。

        本人scope锁串行化同主体写入；由task_id确定UUID，数据库主键再兜底。
        重放终态/用量核对不会生成第二条，也不重置已读。这里不发系统或云通知，
        不保存模型摘要、事件键、主题或Key；客户端打开详情必须再验原任务。
        回写失败让外层整体回滚，不能出现已消费事件键却丢失提醒的半份提交。
        """
        identifier = str(uuid5(NAMESPACE_URL, f"qxb:intelligence-notification:{task_id}"))
        existing = self.store.rows("Notification", id=identifier)
        result = view.get("result")
        publishable = (
            view["status"] == "succeeded"
            and isinstance(result, dict)
            and result.get("no_update") is False
            and bool(result.get("items"))
        )
        if publishable:
            if not existing:
                self.store.add(
                    "Notification",
                    {"kind": "intelligence", "title": "情报有更新", "task_id": task_id, "read_at": None},
                    id=identifier,
                )
                # 只对这一刻已经登记的设备持久入队；与成果/站内提醒共用外层
                # 事务，不调用通道、不回补旧提醒。任一写入失败整体回滚。
                from app.modules.notification_delivery.public import enqueue

                enqueue(self.session, self.actor, identifier)
            # 已取消的提醒不得被迟到的重放复活，已读记录同样保持。
            return
        if existing and existing[0]["status"] != "cancelled":
            note = existing[0]
            self.store.change("Notification", identifier, note["version"], note["data"], "cancelled")
