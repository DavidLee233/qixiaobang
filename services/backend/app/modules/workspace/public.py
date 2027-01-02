"""跨模块公开授权端口，供认证组合根保护资料/文件/商业等写请求。

调用者必须先完成身份认证并设置RLS事务上下文，传递同一Session；不commit。
白名单由core根据请求方法和确切路径判断，此端口不导入HTTP也不自行豁免。
"""

from sqlalchemy.orm import Session
from uuid import uuid4

from app.core import Principal
from .domain import require
from .infrastructure import Repository
from .ports import Store

# 对外仅导出工作区拥有的具体桥；实现文件在方法内引用本文件守卫，避免导入环。
# 导入不启动执行器、不注册路由、不创建表；仍由主会显式接请求和后台组合根。
from .task_execution_access import TaskExecutionAccess as TaskExecutionAccess
from .intelligence_access import IntelligenceAccess as IntelligenceAccess


def clean_report_archives(session: Session, actor: Principal, *, all_records: bool = False) -> int:
    """工作区拥有归档清理；组合根复用本人事务，不向执行模块泄露历史表。

    只处理明确失效或注销的报告归档与对应公开副本；不联网、不写账本。
    当前请求读取已即时验源，本入口由定时维护补清冗余正文，异常整体回滚。
    """
    from .application import Workspace
    from .infrastructure import IdentityAdapter
    from .report_archive import ReportArchives
    from .task_flow import TaskFlow

    ws = Workspace(
        Repository(session, actor.tenant_id, actor.user_id),
        Repository(session, actor.tenant_id, ""),
        actor.role,
        IdentityAdapter(session, actor.user_id),
    )
    return ReportArchives(TaskFlow(session, actor, ws)).clean(all_records=all_records)


def enqueue_saved_message(store: Store, role: str, message_id: str) -> None:
    """工作区内部组合桥：仅从持久适配器取得可信 Session 和权属，不接正文。

    调用者已持本人 scope 锁。缺省关闭时不装配候选服务；开启后候选和消息
    共用当前事务，任何存储失败都回滚消息，不能先提交输入再丢弃候选意图。
    非 SQL 工作区测试端口没有数据库任务能力；生产工作区均使用 Repository。
    局部导入打断 Workspace -> 候选门面 -> MemoryAccess -> Workspace 的装配环。
    """
    if not isinstance(store, Repository):
        return
    settings = store.rows("WatchSettings")
    if not settings or settings[0]["status"] != "active":
        return
    data = settings[0]["data"]
    # 关注候选不依赖记忆写入模式，也不代表已取得扫描、模型或联网授权。
    if data.get("enabled") is True and data.get("auto_extract") is True:
        from .topic_candidates import collect

        collect(store, message_id)
    if not data.get("auto_extract") or data.get("memory_mode") not in ("review", "automatic"):
        return
    from app.modules.memory_candidates.public import enqueue

    enqueue(store.session, Principal(store.owner_id, store.tenant_id, role), message_id)


class ChatAccess:
    """对话模块的公开适配端口；只提供本人活动会话和用户消息追加。

    复用既有workspace作用域锁与撤回/注销写守卫，不让调用者绕过消息来源、
    幂等与对话删除规则。只读核对不获取写锁；追加和取消任务时writable先加锁。
    构造器接收请求事务，不提交、不读取其它用户或企业共享材料。
    """

    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor
        self.store = Repository(session, actor.tenant_id, actor.user_id)

    def writable(self) -> None:
        require_processing_allowed(self.session, self.actor)

    def processing_stamp(self) -> str:
        """冻结本次处理授权代次，重新同意不能使撤回前的旧任务复活。

        Consent不存在时保留旧内测兼容语义；一旦创建或更新，其ID/版本/状态
        都进入代次。只在受信调用链比较，不向客户端暴露身份或同意记录。
        """
        rows = self.store.rows("Consent")
        if not rows:
            return "legacy-unrecorded"
        row = rows[0]
        return f"{row['id']}:{row['version']}:{row['status']}"

    def check(self, conversation_id: str) -> None:
        row = self.store.get("Conversation", conversation_id)
        require(row["status"] == "active", 404, "not_found", "会话已删除")

    def append(self, conversation_id: str, content: str, client_id: str) -> str:
        self.check(conversation_id)
        old = self.store.rows("Message", conversation_id=conversation_id, client_id=client_id)
        if old:
            require(
                old[0]["status"] == "active" and old[0]["data"].get("content") == content,
                409,
                "idempotency_conflict",
                "相同消息标识不能提交不同内容",
            )
            return str(old[0]["id"])
        row = self.store.add(
            "Message",
            {"role": "user", "content": content},
            conversation_id=conversation_id,
            client_id=client_id,
        )
        enqueue_saved_message(self.store, self.actor.role, str(row["id"]))
        return str(row["id"])

    def chat_context(self, conversation_id: str, message_id: str, max_bytes: int) -> list[dict[str, str]]:
        """只读取本人当前对话的有限文本；先授权，再选截至本问题的最近消息。

        不读取企业共享材料、文件、记忆或任意URL。按UTF-8字节保守限制输入，
        不把跨页内容默认为可外发；上下文增强将在独立授权检索切片实现。
        """
        self.check(conversation_id)
        rows = self.store.recent_chat_messages(conversation_id, message_id)
        source = next((row for row in rows if row["id"] == message_id and row["status"] == "active"), None)
        require(source is not None, 404, "not_found", "问题已删除")
        assert source is not None
        selected: list[dict[str, str]] = []
        total = 0
        for row in reversed(rows):
            if (row["created_at"], row["id"]) > (source["created_at"], source["id"]) or row[
                "status"
            ] != "active":
                continue
            role, content = row["data"].get("role"), row["data"].get("content")
            if role not in {"user", "assistant"} or not isinstance(content, str) or not content.strip():
                continue
            size = len(content.encode("utf-8")) + 32
            if total + size > max_bytes or len(selected) >= 16:
                break
            selected.append({"role": role, "content": content})
            total += size
        require(
            bool(selected) and selected[0]["content"] == source["data"].get("content"),
            422,
            "chat_input_too_large",
            "问题超出当前问答输入上限，请缩短内容",
        )
        return list(reversed(selected))

    def append_answer(self, conversation_id: str, content: str) -> str:
        """仅受信执行器在终结事务追加；同事务任务终态使重复结果不会重复写消息。"""
        self.check(conversation_id)
        row = self.store.add(
            "Message",
            {"role": "assistant", "content": content},
            conversation_id=conversation_id,
            client_id=str(uuid4()),
        )
        return str(row["id"])


def require_processing_allowed(session: Session, actor: Principal) -> str:
    """锁住本人写作用域直到请求提交，阻断撤回与其它模块写操作之间的竞争。

    无Consent记录维持内测既有兼容语义；明确撤回后拒绝后续写处理，注销请求
    不能靠重新同意复活。GET不应调用本函数，以保留查看/退出/行使数据权利入口。
    """
    consent, deletion = Repository(session, actor.tenant_id, actor.user_id).lock_processing_state()
    require(deletion is None, 409, "account_deleting", "账号正在注销")
    require(consent is None or consent.status == "active", 403, "consent_withdrawn", "请先重新确认隐私同意")
    # 只返回本次加锁核验的代次，与 ChatAccess.processing_stamp 使用相同格式。
    # 后续事务仍须重新取锁与核验，不能凭代次字符串授予读取权。
    return "legacy-unrecorded" if consent is None else f"{consent.id}:{consent.version}:{consent.status}"


class NotificationAccess:
    """工作区拥有的通知授权桥，投递模块不能读取工作区私表。

    发送和回执均重新读取本人设置/同意及原情报成果。权限代次进摘要，关闭再
    开启也不会复活旧意图。与任务执行采用相同本人→企业锁序，不联网。
    """

    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor
        self.store = Repository(session, actor.tenant_id, actor.user_id)

    def lock(self) -> None:
        TaskExecutionAccess(self.session, self.actor).lock()

    def writable(self) -> None:
        require_processing_allowed(self.session, self.actor)

    def stamp(self) -> str:
        import hashlib
        from app.identity import processing_identity_active

        if not processing_identity_active(self.session, self.actor) or self.store.rows("DeletionRequest"):
            return ""
        consent, settings = self.store.rows("Consent"), self.store.rows("WatchSettings")
        if consent and consent[0]["status"] != "active":
            return ""
        if not settings or settings[0]["status"] != "active" or not settings[0]["data"].get("enabled"):
            return ""
        facts = [(row["id"], row["version"], row["status"]) for row in consent + settings]
        return hashlib.sha256(repr(facts).encode("utf-8")).hexdigest()

    def available(self, notification_id: str) -> bool:
        from .application import Workspace
        from .infrastructure import IdentityAdapter
        from .task_flow import TaskFlow
        from .domain import WorkspaceError

        try:
            note = self.store.get("Notification", notification_id)
        except WorkspaceError as exc:
            if exc.code == "not_found":
                return False
            raise
        if note["data"].get("kind") != "intelligence":
            return False
        ws = Workspace(
            self.store,
            Repository(self.session, self.actor.tenant_id, ""),
            self.actor.role,
            IdentityAdapter(self.session, self.actor.user_id),
        )
        return bool(TaskFlow(self.session, self.actor, ws).notification(note)["data"].get("available"))
