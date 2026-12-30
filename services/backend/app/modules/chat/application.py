"""可靠对话用例：权限、幂等、状态与事务内消息/意图的一致性。

HTTP入口提供同一请求事务的端口实现；应用服务不执行外部IO。独立准入端口
仅在业务开关、路由与预算齐备时预留并排队，否则明确blocked。不能把配置
保存或已配置Key解释成自动外发，旧blocked意图永远不自动恢复为收费任务。
"""

import hashlib
import json
from typing import Any

from .domain import cancellable, require
from .ports import Admission, ConversationAccess, RunStore


class Chat:
    def __init__(
        self, store: RunStore, conversations: ConversationAccess, admission: Admission | None = None
    ):
        self.store, self.conversations = store, conversations
        self.admission = admission

    def create(
        self,
        conversation_id: str,
        content: str,
        client_id: str,
        use_knowledge: bool = False,
        skill_id: str = "general",
        sources: dict[str, Any] | None = None,
        use_company_profile: bool = False,
        use_memories: bool = False,
        stream: bool = False,
        semantic_memories: bool = False,
    ) -> dict[str, Any]:
        self.conversations.writable()
        self.conversations.check(conversation_id)
        # 长度分隔并独立命名新意图，避免把用户能输入的分隔符当作可信元数据。
        # 默认选项继续使用旧摘要，与首切片的历史重放保持兼容。
        require("\x00" not in content, 422, "CHAT_INVALID_TEXT", "问题含有不支持的字符")
        material = (
            content
            if not use_knowledge and skill_id == "general"
            else "\x00"
            + json.dumps(
                ["chat-intent-2", content, use_knowledge, skill_id], ensure_ascii=False, separators=(",", ":")
            )
        )
        if sources:
            material = "\x00" + json.dumps(
                ["chat-intent-3", content, use_knowledge, skill_id, sources],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        if use_company_profile or use_memories:
            # 只对主动选用档案/记忆的请求引入新意图版本。显式 false 与省略
            # 继续重放旧任务；重试不能把原来未授权的数据悄悄加进同一个任务。
            material = "\x00" + json.dumps(
                [
                    "chat-intent-4",
                    content,
                    use_knowledge,
                    skill_id,
                    sources,
                    use_company_profile,
                    use_memories,
                ],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        if semantic_memories:
            require(use_memories, 422, "CHAT_SEMANTIC_SCOPE", "语义检索须选择本人已确认记忆")
            material = "\x00" + json.dumps(["chat-semantic-1", material])
        if stream:
            material = "\x00" + json.dumps(["chat-intent-stream-1", material], ensure_ascii=False)
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        old = self.store.find(conversation_id, client_id)
        if old is not None:
            require(
                old["content_digest"] == digest,
                409,
                "CHAT_IDEMPOTENCY_CONFLICT",
                "相同请求标识不能提交不同问题",
            )
            return self.admission.visible(old) if self.admission is not None else old
        message_id = self.conversations.append(conversation_id, content, client_id)
        row = self.store.add(
            {
                "conversation_id": conversation_id,
                "message_id": message_id,
                "client_id": client_id,
                "content_digest": digest,
                "status": "blocked",
                "error_code": "generation_not_connected",
            }
        )
        return (
            self.admission.admit(
                row,
                use_knowledge,
                skill_id,
                sources,
                use_company_profile,
                use_memories,
                **({"stream": True} if stream else {}),
                **({"semantic_memories": True} if semantic_memories else {}),
            )
            if self.admission is not None
            else row
        )

    def get(self, run_id: str) -> dict[str, Any]:
        row = self.store.get(run_id)
        self.conversations.check(row["conversation_id"])
        return self.admission.visible(row) if self.admission is not None else row

    def list(self, conversation_id: str, page: int, size: int) -> dict[str, Any]:
        self.conversations.check(conversation_id)
        rows = self.store.list_runs(conversation_id, (page - 1) * size, size)
        return {
            "items": [self.admission.visible(row) for row in rows] if self.admission is not None else rows,
            "page": page,
            "page_size": size,
        }

    def cancel(self, run_id: str) -> dict[str, Any]:
        self.conversations.writable()
        row = self.get(run_id)
        if row["status"] in {"cancelled", "stopping"}:
            return row
        if row["status"] == "running" and self.admission is not None:
            return self.admission.stop(row)
        require(cancellable(row["status"]), 409, "CHAT_NOT_CANCELLABLE", "任务当前不能直接取消，请刷新状态")
        if self.admission is not None:
            self.admission.cancel(row)
        cancelled = self.store.cancel(run_id)
        return self.admission.visible(cancelled) if self.admission is not None else cancelled

    def events(self, run_id: str, after: int, size: int) -> dict[str, Any]:
        self.get(run_id)
        items = self.store.events(run_id, after, size)
        return {"items": items, "next_after": items[-1]["sequence"] if items else after}

    def usage(self, run_id: str) -> dict[str, Any]:
        row = self.get(run_id)
        require(self.admission is not None, 503, "CHAT_USAGE_UNAVAILABLE", "用量记录尚未部署")
        assert self.admission is not None
        return self.admission.usage(row)
