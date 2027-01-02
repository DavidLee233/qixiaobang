"""阶段二真实业务用例：事务由调用者持有，写操作先锁所有者作用域。

企业共享资料另用企业锁。不可向客户端开放任意状态写入、任意 assistant 消息、
任意诊断正文或快照正文；权限与状态必须在服务端计算。没有外部适配器的任务
保留 blocked 原因和尝试次数；绝不将占位文本写成 AI 成果。
"""

import secrets
import hashlib
from datetime import timedelta
from typing import Any, Callable

from . import topic_candidates as candidates
from .domain import CATEGORIES, company_step, completeness, instant, now, require
from .ports import IdentityLifecycle, Store

LEGAL_VERSION = "phase-02-2026-12-21"
LEGAL = {
    "terms": "企小帮邀请内测协议：用户仅提交有权处理的材料。当前为阶段二，外部模型、转写、搜索、硬件及推送未接通，不提供这些处理结果，不实际扣费。请勿提交真实敏感材料。",
    "privacy": "企小帮内测隐私说明：账号与企业隔离保存资料、私有消息和记忆。仅用户选定的消息可公开为限时快照。日志由用户主动提交且只接受脱敏技术字段。撤回将停止本工作区处理并撤销登录会话；注销立即限制访问，文件和身份清理由后台任务及所属模块处理，未完成会明确显示。",
}


def page(rows: list[dict[str, Any]], number: int = 1, size: int = 20) -> dict[str, Any]:
    require(number >= 1 and 1 <= size <= 100, 422, "invalid_page", "分页范围无效")
    start = (number - 1) * size
    return {"items": rows[start : start + size], "total": len(rows), "page": number, "page_size": size}


class Workspace:
    """一个认证主体的应用服务；共享企业读写通过单独 company store 进行。"""

    def __init__(
        self,
        store: Store,
        company: Store,
        role: str,
        identity: IdentityLifecycle,
        avatar_validator: Callable[[str], None] | None = None,
        account_cleaner: Callable[[], dict[str, int]] | None = None,
    ):
        self.store, self.company, self.role, self.identity = store, company, role, identity
        self.avatar_validator = avatar_validator
        self.account_cleaner = account_cleaner

    def writable(self) -> None:
        """撤回后主体即使被重新发令牌也不能继续处理；需显式重新同意。

        注销请求则不允许通过重新同意复活。取锁后检查避免与撤回并发越过边界。
        """
        self.store.lock()
        require(not self.store.rows("DeletionRequest"), 409, "account_deleting", "账号正在注销")
        consent = self.store.rows("Consent")
        require(
            not consent or consent[0]["status"] == "active", 403, "consent_withdrawn", "请先重新确认隐私同意"
        )

    def save(
        self, kind: str, data: dict[str, Any], version: int, store: Store | None = None
    ) -> dict[str, Any]:
        target = store or self.store
        existing = target.rows(kind)
        if existing:
            row = target.change(kind, existing[0]["id"], version, data, "active")
        else:
            require(version == 0, 409, "version_conflict", "新资料版本应为0")
            row = target.add(kind, data)
        target.revision(kind, row)
        return row

    def profile(self) -> dict[str, Any]:
        rows = self.store.rows("Profile")
        return (
            rows[0]
            if rows
            else {"version": 0, "data": {"nickname": "", "gender": "unknown", "avatar_file_id": None}}
        )

    def update_profile(self, values: dict[str, Any], version: int) -> dict[str, Any]:
        self.writable()
        # 头像必须经过文件模块公开授权校验，不能将他人的文件ID冒充本人头像。
        if values.get("avatar_file_id"):
            require(
                self.avatar_validator is not None,
                501,
                "avatar_authorization_unconfigured",
                "头像文件授权接口尚未接通",
            )
            assert self.avatar_validator is not None
            self.avatar_validator(values["avatar_file_id"])
        return self.save("Profile", {**self.profile()["data"], **values}, version)

    def company_summary(self) -> dict[str, Any]:
        rows = self.company.rows("CompanyProfile")
        row = rows[0] if rows else {"version": 0, "data": {"steps": {}, "completeness": 0}}
        return {**row, "position": self.profile()["data"].get("position", "")}

    def draft(self) -> dict[str, Any]:
        require(self.role == "admin", 403, "admin_required", "只有管理员可读取企业草稿")
        rows = self.company.rows("CompanyDraft")
        row = rows[0] if rows else {"version": 0, "data": {"steps": {}, "current_step": 1}}
        return {**row, "position": self.profile()["data"].get("position", "")}

    def update_draft(self, step: int, values: dict[str, Any], version: int) -> dict[str, Any]:
        self.writable()
        require(self.role == "admin", 403, "admin_required", "只有管理员可修改企业资料")
        self.company.lock()
        current = self.draft()["data"]
        cleaned = company_step(step, values)
        if step == 1 and "position" in cleaned:
            # ADR03岗位属于成员个人；不能写入共享发布档案或企业历史版本。
            personal = self.profile()
            self.save(
                "Profile", {**personal["data"], "position": cleaned.pop("position")}, personal["version"]
            )
        steps = {**current["steps"], str(step): cleaned}
        return self.save(
            "CompanyDraft",
            {"steps": steps, "current_step": step, "completeness": completeness(steps)},
            version,
            self.company,
        )

    def publish_company(self, draft_version: int, profile_version: int) -> dict[str, Any]:
        self.writable()
        require(self.role == "admin", 403, "admin_required", "只有管理员可发布企业资料")
        self.company.lock()
        draft = self.draft()
        require(draft["version"] == draft_version, 409, "version_conflict", "草稿已更新")
        steps = draft["data"]["steps"]
        require(
            all(steps.get("1", {}).get(key) for key in ("full_name", "industry")),
            422,
            "company_incomplete",
            "请填写企业全称与行业",
        )
        # 后三步允许跳过，完整度按字段如实计算；发布版本才可作为后续模型资料来源。
        return self.save(
            "CompanyProfile",
            {"steps": steps, "completeness": completeness(steps), "draft_version": draft_version},
            profile_version,
            self.company,
        )

    def company_versions(self) -> list[dict[str, Any]]:
        rows = self.company.rows("CompanyProfile")
        return (
            self.company.rows("Revision", resource_type="CompanyProfile", resource_id=rows[0]["id"])
            if rows
            else []
        )

    def conversations(self, number: int, size: int) -> dict[str, Any]:
        return page(list(reversed(self.store.rows("Conversation", status="active"))), number, size)

    def conversation(self, resource_id: str) -> dict[str, Any]:
        row = self.store.get("Conversation", resource_id)
        require(row["status"] == "active", 404, "not_found", "会话已删除")
        return row

    def create_conversation(self, title: str) -> dict[str, Any]:
        self.writable()
        return self.store.add("Conversation", {"title": title})

    def edit_conversation(self, resource_id: str, version: int, title: str | None) -> dict[str, Any]:
        self.writable()
        row = self.conversation(resource_id)
        updated = self.store.change(
            "Conversation",
            resource_id,
            version,
            {"title": title or row["data"]["title"]},
            "deleted" if title is None else "active",
        )
        if title is None:
            candidates.clear(self.store, source_id=resource_id)
            # 同一锁下撤销快照并 tombstone 消息，公开访问仍会复查源状态。
            for share in self.store.rows("Share"):
                if share["data"].get("conversation_id") == resource_id:
                    status = "source_deleted" if share["status"] == "active" else share["status"]
                    self.store.change(
                        "Share", share["id"], share["version"], {**share["data"], "messages": []}, status
                    )
            for message in self.store.rows("Message", conversation_id=resource_id):
                self.store.change("Message", message["id"], message["version"], {}, "deleted")
        return updated

    def messages(self, resource_id: str, number: int, size: int) -> dict[str, Any]:
        self.conversation(resource_id)
        return page(self.store.rows("Message", conversation_id=resource_id, status="active"), number, size)

    def append_message(self, resource_id: str, content: str, client_id: str) -> dict[str, Any]:
        self.writable()
        self.conversation(resource_id)
        rows = self.store.rows("Message", conversation_id=resource_id, client_id=client_id)
        if rows:
            require(
                rows[0]["data"].get("content") == content,
                409,
                "idempotency_conflict",
                "相同消息标识不能提交不同内容",
            )
            return rows[0]
        row = self.store.add(
            "Message", {"role": "user", "content": content}, conversation_id=resource_id, client_id=client_id
        )
        # 仅新消息入队；旧幂等消息在自动提取后来开启时不能重新获得处理授权。
        # 门面从工作区持久适配器取得 Session/权属，业务层不接触 ORM 或候选表。
        from .public import enqueue_saved_message

        enqueue_saved_message(self.store, self.role, str(row["id"]))
        return row

    def memories(
        self, category: str | None, query: str, status: str | None, number: int, size: int
    ) -> dict[str, Any]:
        require(category is None or category in CATEGORIES, 422, "invalid_category", "记忆分类无效")
        require(status in (None, "active", "disabled"), 422, "invalid_status", "记忆状态无效")
        rows = [row for row in self.store.rows("Memory") if row["status"] != "deleted"]
        counts = {key: sum(row["data"]["category"] == key for row in rows) for key in CATEGORIES}
        rows = [
            row
            for row in rows
            if (category is None or row["data"]["category"] == category)
            and (status is None or row["status"] == status)
            and query.casefold() in (row["data"]["key"] + " " + row["data"]["value"]).casefold()
        ]
        result = page(list(reversed(rows)), number, size)
        result["category_counts"] = counts
        result["page_active_count"] = sum(self.memory_effective(row) for row in result["items"])
        return result

    @staticmethod
    def memory_effective(row: dict[str, Any]) -> bool:
        until = row["data"].get("valid_until")
        return str(row["status"]) == "active" and (not until or instant(until) > now())

    def memory(self, resource_id: str) -> dict[str, Any]:
        row = self.store.get("Memory", resource_id)
        require(row["status"] != "deleted", 404, "not_found", "记忆已删除")
        return row

    def save_memory(
        self,
        values: dict[str, Any],
        status: str,
        resource_id: str | None = None,
        version: int = 0,
        *,
        source_meeting_id: str | None = None,
        source_review_id: str | None = None,
    ) -> dict[str, Any]:
        self.writable()
        require(values["category"] in CATEGORIES, 422, "invalid_category", "记忆分类无效")
        # 反查编号只能由确认桥在创建时传入，后续只从服务端旧版本恢复。
        if "review_id" in values:
            values = {key: value for key, value in values.items() if key != "review_id"}
        if values.get("valid_until"):
            instant(values["valid_until"])
        if resource_id:
            old = self.memory(resource_id)
            # 来源只认首次写入时的服务端记录。复盘经验是本人独立撰写的手工记忆，
            # 编辑和停启也必须保留反查编号与确认标记，不能从请求体重新指定。
            values = {**values, "source": old["data"]["source"]}
            if "review_id" in old["data"]:
                values["review_id"] = old["data"]["review_id"]
                values["confirmed"] = old["data"].get("confirmed") is True
                # 只改正文或停启时，旧客户端可能未回传期限，不能因此变成永久记忆。
                if not values.get("valid_until"):
                    values["valid_until"] = old["data"].get("valid_until")
            # 手改内容不能丢弃候选来源版本：否则修改原消息后旧事实可能被再次
            # 召回。只保留服务端旧 provenance，忽略调用方任何替换企图。
            if "candidate_provenance" in old["data"]:
                values["candidate_provenance"] = old["data"]["candidate_provenance"]
                values["confirmed"] = old["data"].get("confirmed", True)
            row = self.store.change("Memory", resource_id, version, values, status)
        else:
            source = values.get("source_message_id")
            if source_meeting_id is not None:
                # 只供 MemoryAccess 在有效执行结果/转写/同意快照重验后调用，HTTP
                # DTO 不开放此参数。真正会议来源写入原 JSON，不伪造 user 消息，
                # 不改变旧 source_message_id 行为；编辑仍保留服务端原来源/溯源。
                meeting = self.store.get("Task", source_meeting_id)
                provenance = values.get("candidate_provenance", {})
                require(
                    not source
                    and meeting["kind"] == "meeting"
                    and meeting["status"] == "succeeded"
                    and provenance.get("source_kind") == "meeting"
                    and provenance.get("source_version") == meeting["version"],
                    409,
                    "invalid_source",
                    "会议来源未经有效确认",
                )
            if source:
                message = self.store.get("Message", source)
                self.conversation(message["conversation_id"])
                require(message["status"] == "active", 422, "invalid_source", "来源消息已删除")
            values = {key: value for key, value in values.items() if key != "source_message_id"}
            values["source"] = (
                {"kind": "meeting", "id": source_meeting_id}
                if source_meeting_id is not None
                else {"kind": "message" if source else "manual", "id": source}
            )
            if source_review_id is not None:
                # 仅复盘确认桥使用此关键字，普通记忆 DTO 不提供入口。保留手工来源的
                # id=None 约束，反查编号不代表可读取原卡，也不绕过候选记忆的验源。
                require(
                    source is None and source_meeting_id is None and "candidate_provenance" not in values,
                    409,
                    "invalid_source",
                    "复盘经验不能混用其他记忆来源",
                )
                values["review_id"] = source_review_id
                values["confirmed"] = True
            row = self.store.add("Memory", values, status)
        self.store.revision("Memory", row)
        return row

    def delete_memory(self, resource_id: str, version: int) -> dict[str, Any]:
        self.writable()
        row = self.memory(resource_id)
        deleted = self.store.change("Memory", resource_id, version, row["data"], "deleted")
        self.store.revision("Memory", deleted)
        return deleted

    def memory_versions(self, resource_id: str) -> list[dict[str, Any]]:
        self.memory(resource_id)
        return self.store.rows("Revision", resource_type="Memory", resource_id=resource_id)

    def tasks(self, kind: str, status: str | None, number: int, size: int) -> dict[str, Any]:
        require(
            status in (None, "blocked", "queued", "running", "succeeded", "failed", "cancelled"),
            422,
            "invalid_status",
            "任务状态无效",
        )
        # 删除保留最小幂等事实，但不应继续出现在正常列表及统计中。
        rows = [row for row in self.store.rows("Task", kind=kind) if row["status"] != "deleted"]
        result = page(
            list(reversed([row for row in rows if status is None or row["status"] == status])), number, size
        )
        result["counts"] = {
            key: sum(row["status"] == key for row in rows)
            for key in ("blocked", "queued", "running", "succeeded", "failed", "cancelled")
        }
        return result

    def create_task(self, kind: str, title: str, request_key: str) -> dict[str, Any]:
        self.writable()
        if kind == "intelligence":
            require(self.watch_settings()["data"]["enabled"], 409, "intelligence_disabled", "请先启用情报")
            require(self.topics(1, 1)["enabled_count"] > 0, 409, "no_topics", "请先启用关注方向")
        require(
            kind in ("meeting", "report", "chat", "intelligence", "voice"),
            422,
            "invalid_kind",
            "任务类型无效",
        )
        rows = self.store.rows("Task", kind=kind, request_key=request_key)
        if rows:
            require(rows[0]["data"]["title"] == title, 409, "idempotency_conflict", "重复任务参数不一致")
            return rows[0]
        return self.store.add(
            "Task",
            {
                "title": title,
                "attempt": 0,
                "blocked_reason": "external_provider_not_connected",
                "result": None,
            },
            "blocked",
            kind=kind,
            request_key=request_key,
        )

    def retry_task(self, resource_id: str, version: int) -> dict[str, Any]:
        self.writable()
        row = self.store.get("Task", resource_id)
        require(row["status"] in ("blocked", "failed"), 409, "invalid_transition", "任务当前不可重试")
        return self.store.change(
            "Task",
            resource_id,
            version,
            {
                **row["data"],
                "attempt": row["data"]["attempt"] + 1,
                "blocked_reason": "external_provider_not_connected",
            },
            "blocked",
        )

    def preview_share(self, conversation_id: str, message_ids: list[str]) -> dict[str, Any]:
        self.conversation(conversation_id)
        require(
            1 <= len(message_ids) <= 100 and len(set(message_ids)) == len(message_ids),
            422,
            "invalid_selection",
            "请选择1到100条不同消息",
        )
        messages = self.store.rows("Message", conversation_id=conversation_id, status="active")
        by_id = {message["id"]: message for message in messages}
        require(set(message_ids) <= set(by_id), 404, "not_found", "选定消息不存在或不可访问")
        # 按消息持久化顺序，不接受客户端提供角色/正文/隐藏上下文或附件 URL。
        selected = [message for message in messages if message["id"] in message_ids]
        return {
            "conversation_id": conversation_id,
            "messages": [
                {"id": row["id"], "role": row["data"]["role"], "content": row["data"]["content"]}
                for row in selected
            ],
        }

    def create_share(self, conversation_id: str, message_ids: list[str], expires_at: str) -> dict[str, Any]:
        self.writable()
        expiry = instant(expires_at)
        require(now() < expiry <= now() + timedelta(days=30), 422, "invalid_expiry", "有效期须在未来30天内")
        snapshot = self.preview_share(conversation_id, message_ids)
        token = secrets.token_urlsafe(32)
        row = self.store.add(
            "Share",
            {**snapshot, "expires_at": expiry.isoformat()},
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
        )
        return {**row, "token": token, "public_path": f"/api/v1/public/shares/{token}"}

    @staticmethod
    def share_status(row: dict[str, Any]) -> str:
        if row["status"] != "active":
            return str(row["status"])
        return "expired" if instant(row["data"]["expires_at"]) <= now() else "active"

    def _share_view(self, row: dict[str, Any]) -> dict[str, Any]:
        # 历史失效链接也可能保留删除前的快照。列表及撤销重放只展示生命周期信息。
        if self.share_status(row) != "active":
            return {**row, "data": {**row["data"], "messages": []}}
        return row

    def shares(self, status: str | None, number: int, size: int) -> dict[str, Any]:
        require(
            status in (None, "active", "revoked", "expired", "source_deleted"),
            422,
            "invalid_status",
            "分享状态无效",
        )
        rows = [
            {**self._share_view(row), "effective_status": self.share_status(row)}
            for row in self.store.rows("Share")
        ]
        return page(
            list(reversed([row for row in rows if status is None or row["effective_status"] == status])),
            number,
            size,
        )

    def revoke_share(self, resource_id: str) -> dict[str, Any]:
        self.store.lock()
        row = self.store.get("Share", resource_id)
        return self._share_view(
            row
            if row["status"] != "active"
            else self.store.change("Share", resource_id, row["version"], row["data"], "revoked")
        )

    def read_public_share(self, token: str, owner_store: Any) -> dict[str, Any]:
        row = self.store.public_share(token)
        require(row is not None, 404, "not_found", "分享不存在")
        assert row is not None
        source = owner_store(row["tenant_id"], row["owner_id"])
        # 公共读取与删源/撤回共用锁；已读网页副本无法收回，后续请求即时阻断。
        source.lock()
        row = source.get("Share", row["id"])
        require(self.share_status(row) == "active", 410, "share_unavailable", "分享已失效")
        conversation = source.get("Conversation", row["data"]["conversation_id"])
        require(conversation["status"] == "active", 410, "source_deleted", "分享来源已删除")
        for message in row["data"]["messages"]:
            require(
                source.get("Message", message["id"])["status"] == "active",
                410,
                "source_deleted",
                "分享来源已删除",
            )
        return {"messages": row["data"]["messages"], "expires_at": row["data"]["expires_at"]}

    def watch_settings(self) -> dict[str, Any]:
        rows = self.store.rows("WatchSettings")
        return (
            rows[0]
            if rows
            else {"version": 0, "data": {"enabled": False, "auto_extract": False, "memory_mode": "review"}}
        )

    def update_watch_settings(self, values: dict[str, Any], version: int) -> dict[str, Any]:
        self.writable()
        # 旧客户端只提交原三项设置，不应悄悄抹掉新的独立关联选择；授权仍由
        # 保存后的递增总版本使旧任务/自动计划失效，不能静默延续旧周期授权。
        current = self.watch_settings()["data"]
        if "association" in current:
            values = {**values, "association": current["association"]}
        row = self.save("WatchSettings", values, version)
        if not (values["enabled"] and values.get("auto_extract")):
            candidates.clear(self.store)
        if not values["enabled"]:
            self.stop_intelligence()
        return row

    def intelligence_association(self) -> dict[str, Any]:
        """读取本人独立授权，不创建默认记录，不读取档案/记忆正文或联网。

        与总设置共享同一乐观版本，避免两个页面并发保存覆盖彼此。默认旧规则、
        不关联；部署/模型开关不在此接口写入。撤回或注销后拒绝继续处理。
        """
        self.writable()
        row = self.watch_settings()
        value = row["data"].get("association", {})
        return {
            "version": row["version"],
            "use_company_profile": value.get("use_company_profile", False),
            "use_memories": value.get("use_memories", False),
            "change_rule": value.get("change_rule", "legacy"),
        }

    def update_intelligence_association(
        self, values: dict[str, Any], version: int, confirmed: bool
    ) -> dict[str, Any]:
        """明确选择后合并原总设置；调用方事务统一提交，不改既有资料或旧任务。

        每次含私有背景或新规则的保存均确认；取消不发PUT，默认不拓宽旧授权。
        数据仅留本人WatchSettings及既有版本审计；无新表、迁移或默认计划。
        """
        self.writable()
        require(
            set(values) == {"use_company_profile", "use_memories", "change_rule"}
            and type(values["use_company_profile"]) is bool
            and type(values["use_memories"]) is bool
            and isinstance(values["change_rule"], str)
            and values["change_rule"] in {"legacy", "evidence-v1", "baseline-v1"}
            and type(confirmed) is bool,
            422,
            "invalid_association",
            "请核对情报关联设置",
        )
        require(
            confirmed
            or not (
                values["use_company_profile"] or values["use_memories"] or values["change_rule"] != "legacy"
            ),
            422,
            "confirmation_required",
            "请确认私有背景与变化规则用于情报分析",
        )
        self.save("WatchSettings", {**self.watch_settings()["data"], "association": values}, version)
        return self.intelligence_association()

    def stop_intelligence(self) -> None:
        for row in self.store.rows("Task", kind="intelligence"):
            if row["status"] in ("queued", "blocked"):
                self.store.change("Task", row["id"], row["version"], row["data"], "cancelled")
        for row in self.store.rows("Notification"):
            # 新情报提醒在成果提交后即为active；关闭授权要同步停用，重新开启
            # 不能复活旧提醒。兼容原pending投递意图，不取消其它类型的活动通知。
            if row["status"] == "pending" or (
                row["status"] == "active" and row["data"].get("kind") == "intelligence"
            ):
                self.store.change("Notification", row["id"], row["version"], row["data"], "cancelled")

    def topics(self, number: int, size: int) -> dict[str, Any]:
        all_rows = self.store.rows("WatchTopic")
        rows = [row for row in all_rows if row["status"] in candidates.FORMAL]
        settings = self.watch_settings()["data"]
        pending = (
            [row for row in all_rows if row["status"] == "candidate"]
            if settings["enabled"] and settings.get("auto_extract")
            else []
        )
        return {
            **page(rows, number, size),
            "enabled_count": sum(row["status"] == "active" for row in rows),
            "candidates": candidates.preview(self.store, pending),
            "candidate_count": len(pending),
        }

    def review_topic(self, resource_id: str, version: int, decision: str, confirmed: bool) -> dict[str, Any]:
        """本人作用域锁串行化确认、删源和撤权。手工同名保存会使旧候选失效。"""
        self.writable()
        require(
            confirmed and decision in {"accept", "dismiss"},
            422,
            "confirmation_required",
            "请明确确认此次操作",
        )
        row = self.store.get("WatchTopic", resource_id)
        require(row["status"] == "candidate", 409, "candidate_closed", "候选已处理或失效，请刷新")
        settings = self.watch_settings()["data"]
        require(
            settings["enabled"] and settings.get("auto_extract") is True,
            409,
            "extraction_disabled",
            "已关闭关注提取",
        )
        require(candidates.source_title(self.store, row) is not None, 409, "source_unavailable", "来源已失效")
        return candidates.decide(self.store, row, version, decision == "accept")

    def save_topic(
        self, text: str, enabled: bool, resource_id: str | None = None, version: int = 0
    ) -> dict[str, Any]:
        self.writable()
        normalized = " ".join(text.split())
        require(bool(normalized), 422, "invalid_topic", "关注方向不能为空")
        require(
            not any(
                row["id"] != resource_id
                and row["status"] in candidates.FORMAL
                and candidates.normalize(row["data"]["text"]).casefold()
                == candidates.normalize(normalized).casefold()
                for row in self.store.rows("WatchTopic")
            ),
            409,
            "duplicate_topic",
            "关注方向已存在",
        )
        if resource_id:
            old = self.store.get("WatchTopic", resource_id)
            require(old["status"] in candidates.FORMAL, 404, "not_found", "关注方向不可用")
            candidates.clear(self.store, text=normalized)
            return self.store.change(
                "WatchTopic", resource_id, version, {"text": normalized}, "active" if enabled else "disabled"
            )
        candidates.clear(self.store, text=normalized)
        return self.store.add("WatchTopic", {"text": normalized}, "active" if enabled else "disabled")

    def delete_topic(self, resource_id: str, version: int) -> dict[str, Any]:
        self.writable()
        row = self.store.get("WatchTopic", resource_id)
        require(row["status"] in candidates.FORMAL, 404, "not_found", "关注方向不可用")
        return self.store.change("WatchTopic", resource_id, version, row["data"], "deleted")

    def notifications(self, unread: bool, number: int, size: int) -> dict[str, Any]:
        # 失效行动提醒保留原记录供调度去重和旧链接核验，但已经不能标记已读。
        # 在计算总数、切页之前移出列表，不伪造阅读时间；情报和旧通知沿用原显示规则。
        visible = []
        for row in reversed(self.store.rows("Notification")):
            data = row["data"]
            if data.get("kind") == "metric_risk" and self.role != "admin":
                continue
            if data.get("kind") in ("action_deadline", "metric_risk") and row["status"] in (
                "cancelled",
                "deleted",
            ):
                continue
            if not unread or not data.get("read_at"):
                visible.append(row)
        return page(visible, number, size)

    def mark_notification(self, resource_id: str) -> dict[str, Any]:
        self.writable()
        row = self.store.get("Notification", resource_id)
        if row["data"].get("read_at"):
            return row
        return self.store.change(
            "Notification", resource_id, row["version"], {**row["data"], "read_at": now().isoformat()}
        )

    def consent(self) -> dict[str, Any]:
        rows = self.store.rows("Consent")
        return rows[0] if rows else {"version": 0, "status": "not_recorded", "data": {}}

    def accept_consent(self, legal_version: str, version: int) -> dict[str, Any]:
        self.store.lock()
        require(not self.store.rows("DeletionRequest"), 409, "account_deleting", "账号正在注销")
        require(legal_version == LEGAL_VERSION, 409, "legal_version_changed", "请阅读最新协议")
        return self.save(
            "Consent", {"legal_version": legal_version, "accepted_at": now().isoformat()}, version
        )

    def restrict_processing(self) -> None:
        """撤回/注销的同步边界；大体量物理清理不伪装为已完成。"""
        from .infrastructure import Repository

        if isinstance(self.store, Repository):
            from app.core import Principal
            from app.modules.notification_delivery.public import revoke_account

            revoke_account(
                self.store.session, Principal(self.store.owner_id, self.store.tenant_id, self.role)
            )
        for kind in ("Share", "WatchSettings", "WatchTopic"):
            for row in self.store.rows(kind):
                # 撤回不能把已删或未确认的方向变成可重新启用的正式方向。
                if kind == "WatchTopic" and row["status"] not in candidates.FORMAL:
                    if row["status"] in {"candidate", "dismissed"}:
                        self.store.change(kind, row["id"], row["version"], {}, "deleted")
                    continue
                if kind == "Share" and row["status"] != "active":
                    continue
                status = "revoked" if kind == "Share" else "disabled"
                data = (
                    {**row["data"], "enabled": False, "auto_extract": False}
                    if kind == "WatchSettings"
                    else row["data"]
                )
                self.store.change(kind, row["id"], row["version"], data, status)
        for row in self.store.rows("Task"):
            if row["status"] in ("queued", "blocked", "running"):
                self.store.change(
                    "Task",
                    row["id"],
                    row["version"],
                    row["data"],
                    "cancel_requested" if row["status"] == "running" else "cancelled",
                )
        self.stop_intelligence()

    def withdraw_consent(self) -> dict[str, Any]:
        self.store.lock()
        rows = self.store.rows("Consent")
        if rows and rows[0]["status"] == "withdrawn":
            self.identity.withdraw()
            return rows[0]
        self.identity.withdraw()
        data = {**(rows[0]["data"] if rows else {}), "withdrawn_at": now().isoformat()}
        row = (
            self.store.change("Consent", rows[0]["id"], rows[0]["version"], data, "withdrawn")
            if rows
            else self.store.add("Consent", data, "withdrawn")
        )
        self.store.revision("Consent", row)
        self.restrict_processing()
        return row

    def feedback(self, content: str, contact: str | None) -> dict[str, Any]:
        self.writable()
        return self.store.add(
            "Feedback", {"content": content, "contact": contact, "resolution": None}, "submitted"
        )

    def diagnostic_preview(self, entries: list[dict[str, Any]]) -> dict[str, Any]:
        # 严格字段白名单比对任意日志文本做正则脱敏可靠：正文、路径、令牌、手机号都无入口。
        allowed_events = {"network_timeout", "http_error", "app_start", "render_error", "upload_failed"}
        sanitized = []
        require(len(entries) <= 200, 422, "diagnostics_too_large", "最多200条技术事件")
        for entry in entries:
            require(
                set(entry) <= {"event", "status_code", "duration_ms"},
                422,
                "unsafe_diagnostics",
                "仅接受技术字段，不接受日志正文",
            )
            require(entry.get("event") in allowed_events, 422, "unsafe_diagnostics", "事件代码不在脱敏白名单")
            clean = {"event": entry["event"]}
            for key, lower, upper in (("status_code", 100, 599), ("duration_ms", 0, 3600000)):
                if key in entry:
                    value = entry[key]
                    require(
                        type(value) is int and lower <= value <= upper,
                        422,
                        "unsafe_diagnostics",
                        "技术指标范围无效",
                    )
                    clean[key] = value
            sanitized.append(clean)
        return {"entries": sanitized, "policy": "technical_fields_only.v1"}

    def submit_diagnostics(self, entries: list[dict[str, Any]], confirmed: bool) -> dict[str, Any]:
        self.writable()
        require(confirmed, 422, "confirmation_required", "请预览并主动确认上传")
        return self.store.add("Diagnostic", self.diagnostic_preview(entries), "received")

    def request_deletion(self, confirmation_password: str) -> dict[str, Any]:
        self.store.lock()
        rows = self.store.rows("DeletionRequest")
        if rows:
            return rows[0]
        # 公开 identity 函数负责密码确认、唯一管理员阻断及账号/会话撤销；失败全部回滚。
        self.identity.delete(confirmation_password)
        self.restrict_processing()
        return self.store.add(
            "DeletionRequest",
            {
                "requested_at": now().isoformat(),
                "scope": ["workspace", "identity", "commerce_files"],
                "blocked_reason": "local_cleanup_pending",
                "access_revoked": True,
                "local_cleanup_complete": False,
                "commerce_cleanup_complete": False,
            },
            "blocked",
        )

    def cleanup_local_account(self, executor: str, reason: str) -> dict[str, Any]:
        """受控维护用例：本地清理和注销状态同事务，失败可重跑。

        不公开HTTP入口，不调用外部服务。仅清理个人数据及历史正文；企业共享
        档案不得按个人注销擅自删除。commerce文件和备份留存尚未确认前，
        整体状态保持blocked，不能把本地成功伪装成跨模块删除完成。
        """
        self.store.lock()
        requests = self.store.rows("DeletionRequest")
        require(
            bool(requests) and requests[0]["data"].get("access_revoked") is True,
            409,
            "deletion_not_requested",
            "须先确认注销并撤销访问",
        )
        require(
            bool(executor.strip()) and bool(reason.strip()), 422, "audit_required", "清理须记录执行人与原因"
        )
        request = requests[0]
        # 新模块可有合法冗余正文（例如ChatRun答案）；通过组合根注入公开端口
        # 同事务清理。即使旧工作区已清理，重跑也要处理后来部署模块的冗余副本。
        additional_counts = self.account_cleaner() if self.account_cleaner is not None else {}
        if request["data"].get("local_cleanup_complete"):
            return request
        kinds = (
            "Profile",
            "Conversation",
            "Message",
            "Memory",
            "Task",
            "Share",
            "WatchSettings",
            "WatchTopic",
            "Notification",
            "Feedback",
            "Diagnostic",
            "Revision",
        )
        counts = {kind: self.store.redact(kind) for kind in kinds}
        counts.update(additional_counts)
        return self.store.change(
            "DeletionRequest",
            request["id"],
            request["version"],
            {
                **request["data"],
                "local_cleanup_complete": True,
                "local_cleaned_at": now().isoformat(),
                "redacted_counts": counts,
                "executor": executor,
                "reason": reason,
                "blocked_reason": "commerce_files_and_identity_retention_pending",
            },
            "blocked",
        )
