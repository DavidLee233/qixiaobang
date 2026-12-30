"""受信任问答执行器的预算端口；复用原账本，不另建余额算法。

每次调用参与调用者事务，先由 workspace 锁定所有者，再由 Commerce 锁账户。
问答预留状态为 held，区别于阶段二一小时自动过期的 reserved；请求已外发但
结果未知时必须保留预留，不能被维护或普通沙盒结算接口当成未执行而释放。
未知费用仅由平台 usage_review 用例在同一事务通过本端口结案，不允许普通
HTTP 或模型任意指定积分调账；结案仍受既有 held 金额上限约束。
"""

from datetime import timedelta
from typing import Any
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core import Principal
from app.providers.common import ObjectRef
from .application import Commerce, record
from .domain import CommerceError, aware, now, positive
from .models import Account, Budget, PrivateFile, Subscription
from .storage import FileStore
from .action_evidence import bind_document as bind_document, read_proof as read_proof
from .audio_infrastructure import MeetingAudio as MeetingAudio
from .audio import (
    AudioManifest as AudioManifest,
    CheckedAudio as CheckedAudio,
    inspect_audio as inspect_audio,
)


def has_active_subscription(session: Session, actor: Principal, *, for_admission: bool = False) -> bool:
    """检查本人已生效的订阅。待支付订单、帮豆余额和管理员角色均不代表订阅。

    调用方设置事务级 RLS。展示只读快照。新增设备确实需要订阅时，才以 FOR SHARE
    保护一条有效记录直到签发事务结束，和退款截短该行有效期的写锁互斥。优先选择
    到期最晚的权益，不锁商业账户、订单或方案。不能跳过正在退款的行，退款可能回滚。
    """
    at = now()
    while True:
        stmt = select(Subscription.expires_at).where(
            Subscription.tenant_id == actor.tenant_id,
            Subscription.owner_id == actor.user_id,
            Subscription.created_at <= at,
            Subscription.expires_at > at,
        )
        if for_admission:
            stmt = stmt.order_by(Subscription.expires_at.desc(), Subscription.id).with_for_update(
                read=True, of=Subscription
            )
        expires_at = session.scalar(stmt.limit(1))
        if expires_at is None:
            return False
        if not for_admission:
            return True
        # 等待写锁期间，退款可把截止时间改为晚于查询开始、但早于取得锁的时刻。
        # 取锁后按新时刻复核；若已失效，下一次查询会排除该行，并检查是否另有有效订阅。
        at = now()
        if aware(expires_at) > at:
            return True


class MeetingFiles:
    """会议生命周期的原音清理端口，只登记删除意图，不在数据库事务内删磁盘。

    调用者先锁 workspace 所有者，再锁商务账户；固定幂等键绑定会议及原音。
    文件已在清理中或已删除时沿用商务幂等结果，不重复回收容量或撤销费用。
    """

    def __init__(self, session: Session, actor: Principal):
        self.service = Commerce(session, actor, "meeting-lifecycle")

    def remove(self, meeting_id: str, file_id: str) -> dict[str, Any]:
        return self.service.remove(f"meeting-delete:{meeting_id}:{file_id}", file_id)


class DecisionFiles:
    """决策侧只访问本企业本人已完成的 PDF；不暴露分片键或存储根目录。"""

    LIMIT = 10 * 1024 * 1024

    def __init__(self, session: Session, actor: Principal):
        self.svc = Commerce(session, actor, "decision-pdf")

    def reference(self, identifier: str) -> ObjectRef | None:
        # 不创建账户或锁额度；读取时仍查真实行状态，删除立即失效。
        row = self.svc.s.execute(
            select(PrivateFile.name, PrivateFile.size_bytes).where(
                *self.svc._scope(PrivateFile),
                PrivateFile.id == identifier,
                PrivateFile.state == "ready",
                PrivateFile.purpose == "document",
                PrivateFile.size_bytes <= self.LIMIT,
            )
        ).first()
        if not row or not row.name.lower().endswith(".pdf"):
            return None
        # 已完成对象不可覆盖；再次上传分配新 UUID。
        return ObjectRef(UUID(identifier), 1, "application/pdf", row.size_bytes)

    def read(self, ref: ObjectRef) -> bytes:
        """锁原账本的读取/删除通道，聚合后验长度与格式；绝不存第二份文件。"""
        try:
            keys = self.svc.download(str(ref.object_id))
            store = FileStore(self.svc.actor.tenant_id, self.svc.actor.user_id)
            data = bytearray()
            for key in keys:
                chunk = store.read(key)
                if len(data) + len(chunk) > ref.size_bytes:
                    raise CommerceError("FILE_NOT_READY", 404)
                data.extend(chunk)
        except OSError:
            raise CommerceError("FILE_NOT_READY", 404) from None
        if len(data) != ref.size_bytes or not data.startswith(b"%PDF-"):
            raise CommerceError("FILE_NOT_READY", 404)
        return bytes(data)


class UploadedDocuments:
    """本地文档预览公开门面：只读本人ready文档，不创建账户或额外持久副本。

    由HTTP入口先校验处理授权，再读取；下载通道与删除共用账本作用域锁。
    预览不是入库授权，结果不能自动变为知识或记忆。文件UUID不可覆盖，版本固定1。
    """

    TYPES = {
        ".csv": "text/csv",
        ".tsv": "text/tab-separated-values",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".pdf": "application/pdf",
        ".txt": "text/plain",
        ".md": "text/markdown",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }

    def __init__(self, session: Session, actor: Principal):
        self.svc = Commerce(session, actor, "local-document-preview")

    def describe(self, file_id: str) -> ObjectRef:
        """仅核对本人可用的文档元数据，不打开文件。用于用户尚未授权识别的进度页。"""
        from pathlib import PurePosixPath

        row = self.svc.s.execute(
            select(PrivateFile.name, PrivateFile.size_bytes).where(
                *self.svc._scope(PrivateFile),
                PrivateFile.id == file_id,
                PrivateFile.state == "ready",
                PrivateFile.purpose == "document",
                PrivateFile.size_bytes <= DecisionFiles.LIMIT,
            )
        ).first()
        if row is None:
            raise CommerceError("FILE_NOT_READY", 404)
        suffix = PurePosixPath(row.name).suffix.lower()
        media_type = self.TYPES.get(suffix)
        if media_type is None:
            raise CommerceError("DOCUMENT_FORMAT_UNSUPPORTED", 422)
        # 表格需要展开表头或共享字符串；先验本人和状态，再拒绝超限原件，避免占用下载锁。
        if suffix in {".csv", ".tsv", ".xlsx"} and row.size_bytes > 1024 * 1024:
            raise CommerceError("DOCUMENT_PARSE_REJECTED", 422)
        return ObjectRef(UUID(file_id), 1, media_type, row.size_bytes)

    def read(self, file_id: str) -> tuple[ObjectRef, bytes]:
        """读取仍从下载端口重新取得账户锁和 ready 状态，不把元数据当作下载许可。"""
        ref = self.describe(file_id)
        keys = self.svc.download(file_id)
        store = FileStore(self.svc.actor.tenant_id, self.svc.actor.user_id)
        content = bytearray()
        try:
            for key in keys:
                block = store.read(key)
                if len(content) + len(block) > ref.size_bytes:
                    raise CommerceError("FILE_NOT_READY", 404)
                content.extend(block)
        except OSError:
            raise CommerceError("FILE_NOT_READY", 404) from None
        if len(content) != ref.size_bytes:
            raise CommerceError("FILE_NOT_READY", 404)
        return ref, bytes(content)


class UsageBudget:
    def __init__(self, session: Session, actor: Principal):
        self.svc = Commerce(session, actor, "chat-run")

    def lock(self) -> None:
        """内部任务会计先锁真实账户，再取自己技术池；不暴露余额ORM或提交事务。"""
        self.svc._account()

    def reserve(self, run_id: str, amount: int) -> str:
        """一次任务唯一预留，入账失败由外层整事务回滚消息/任务/每日额度。"""
        positive(amount)

        def action(account: Account) -> dict[str, Any]:
            budget = Budget(
                tenant_id=self.svc.actor.tenant_id,
                owner_id=self.svc.actor.user_id,
                amount=amount,
                state="held",
                expires_at=now() + timedelta(hours=1),
            )
            self.svc.s.add(budget)
            self.svc.s.flush()
            self.svc._take(amount, budget)
            self.svc._ledger("chat-reserve:" + run_id, "reserve", amount, "usage", budget.id)
            return record(budget, "id amount state")

        result = self.svc._run(
            "chat-reserve:" + run_id, "chat_reserve", {"amount": amount}, action, claim_rewards=False
        )
        return str(result["id"])

    def finish(self, run_id: str, budget_id: str, actual: int) -> None:
        """仅收到可靠用量或确定未发出时结算；相同任务终结重放不重复扣减。"""

        def action(account: Account) -> dict[str, Any]:
            budget = self.svc._owned(Budget, budget_id)
            if budget.state != "held" or actual < 0 or actual > budget.amount:
                raise CommerceError("CHAT_BUDGET_REVIEW_REQUIRED")
            self.svc._finish(budget, actual, "chat-finish:" + run_id, "settled" if actual else "released")
            return record(budget, "id state settled amount")

        self.svc._run(
            "chat-finish:" + run_id,
            "chat_finish",
            {"id": budget_id, "actual": actual},
            action,
            reap=False,
            claim_rewards=False,
        )
