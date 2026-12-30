"""商业模块自有 ORM；不引用身份模块私有表。

账户行是同一租户/所有者所有写操作的串行化入口。交易唯一键、非负约束和
复合外键提供第二道防线；主代理在共享迁移中导入本模块的 Base.metadata。
分片保存专属文件卷中的随机定位；删除意图先提交，物理回收后才释放配额。
"""

from typing import Any
from uuid import uuid4
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base
from .domain import now


def uid() -> str:
    return str(uuid4())


class Account(Base):
    __tablename__ = "commerce_account"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    capacity_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    reserved_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    referral_code: Mapped[str] = mapped_column(String(36), unique=True, default=uid)
    __table_args__ = (
        CheckConstraint(
            "used_bytes >= 0 AND reserved_bytes >= 0 AND capacity_bytes >= used_bytes + reserved_bytes"
        ),
    )


class Operation(Base):
    """只追加的请求结果；相同 key 不允许改变命令或输入，保留执行人及关联 ID。"""

    __tablename__ = "commerce_operation"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    command: Mapped[str] = mapped_column(String(40))
    fingerprint: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    actor_id: Mapped[str] = mapped_column(String(100))
    request_id: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Batch(Base):
    __tablename__ = "commerce_batch"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    source: Mapped[str] = mapped_column(String(40))
    total: Mapped[int] = mapped_column(BigInteger)
    available: Mapped[int] = mapped_column(BigInteger)
    reserved: Mapped[int] = mapped_column(BigInteger, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "owner_id"),
        CheckConstraint("total > 0 AND available >= 0 AND reserved >= 0 AND available + reserved <= total"),
    )


class Ledger(Base):
    """流水不覆盖：预留/释放/消费/发放各记一行，余额由额度批次解释。"""

    __tablename__ = "commerce_ledger"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    operation_key: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(30))
    source: Mapped[str] = mapped_column(String(40))
    amount: Mapped[int] = mapped_column(BigInteger)
    reference_id: Mapped[str] = mapped_column(String(100))
    request_id: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id", "operation_key", "kind"),)


class Budget(Base):
    __tablename__ = "commerce_budget"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    amount: Mapped[int] = mapped_column(BigInteger)
    settled: Mapped[int] = mapped_column(BigInteger, default=0)
    state: Mapped[str] = mapped_column(String(20), default="reserved")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "owner_id"),
        CheckConstraint("amount > 0 AND settled >= 0 AND settled <= amount"),
    )


class Allocation(Base):
    __tablename__ = "commerce_allocation"
    budget_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    amount: Mapped[int] = mapped_column(BigInteger)
    __table_args__ = (
        ForeignKeyConstraint(
            ["budget_id", "tenant_id", "owner_id"],
            ["commerce_budget.id", "commerce_budget.tenant_id", "commerce_budget.owner_id"],
        ),
        ForeignKeyConstraint(
            ["batch_id", "tenant_id", "owner_id"],
            ["commerce_batch.id", "commerce_batch.tenant_id", "commerce_batch.owner_id"],
        ),
        CheckConstraint("amount > 0"),
    )


class Product(Base):
    """发布后的价格版本不可覆盖；当前只有显式测试商品。"""

    __tablename__ = "commerce_product"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer)
    price_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="CNY")
    points: Mapped[int] = mapped_column(BigInteger)
    sandbox: Mapped[bool] = mapped_column(Boolean, default=True)
    # points 为每月发放量；年包不在付款时将十二个月的点数一次性入账。
    months: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    __table_args__ = (
        CheckConstraint("price_minor >= 0 AND points > 0 AND version > 0"),
        CheckConstraint("months IN (1,12)", name="ck_product_months"),
    )


class Order(Base):
    __tablename__ = "commerce_order"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(30), default="pending_payment")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (UniqueConstraint("id", "tenant_id", "owner_id", name="uq_order_owner"),)


class PaymentReceipt(Base):
    """只追加的验单结果。一个订单只能绑定一笔交易，交易号在所有租户间唯一。

    仅接受本地沙盒凭证。商品、价格和权益来源是订单快照；不保存签名、原报文
    或支付密钥。首次验单后即使先到的是退款，也不可改绑另一笔交易或付款时间。
    """

    __tablename__ = "commerce_payment_receipt"
    order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    transaction_id: Mapped[str] = mapped_column(String(36), unique=True)
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        UniqueConstraint("order_id", "tenant_id", "owner_id"),
        ForeignKeyConstraint(
            ["order_id", "tenant_id", "owner_id"],
            ["commerce_order.id", "commerce_order.tenant_id", "commerce_order.owner_id"],
        ),
    )


class PaymentEvent(Base):
    """已验签通知及对账单事实，不按到达时间覆盖。事件号只可重放同一事实。"""

    __tablename__ = "commerce_payment_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    channel: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        CheckConstraint("status IN ('paid','revoked','refunded')"),
        CheckConstraint("channel IN ('notify','statement')"),
        ForeignKeyConstraint(
            ["order_id", "tenant_id", "owner_id"],
            [
                "commerce_payment_receipt.order_id",
                "commerce_payment_receipt.tenant_id",
                "commerce_payment_receipt.owner_id",
            ],
        ),
    )


class PaymentRefund(Base):
    """已验签的单笔退款。全局退款号绑定原凭证及整数分，不可改价或换单。

    一笔可能有多个通知、对账单和重签事件；只在本表求和，不按投递次数计费。
    整单旧凭证没有退款号，仍由原事件表示最终已退满，不伪造明细。
    """

    __tablename__ = "commerce_payment_refund"
    refund_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        CheckConstraint("amount_minor BETWEEN 1 AND 1000000000000"),
        UniqueConstraint("refund_id", "order_id", "tenant_id", "owner_id"),
        ForeignKeyConstraint(
            ["order_id", "tenant_id", "owner_id"],
            [
                "commerce_payment_receipt.order_id",
                "commerce_payment_receipt.tenant_id",
                "commerce_payment_receipt.owner_id",
            ],
        ),
    )


class RefundDelivery(Base):
    """同一事件分渠道留证，保留最初的 PaymentEvent，不覆盖首次投递来源。

    事件号已由主表全局绑定；应用在账户和订单锁下核对其所属订单及退款号。
    复合外键保证核对行不能引用其他主体的退款。重复投递不再追加。
    """

    __tablename__ = "commerce_refund_delivery"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    channel: Mapped[str] = mapped_column(String(12), primary_key=True)
    refund_id: Mapped[str] = mapped_column(String(36))
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        CheckConstraint("channel IN ('notify','statement')"),
        ForeignKeyConstraint(["event_id"], ["commerce_payment_event.event_id"]),
        ForeignKeyConstraint(
            ["refund_id", "order_id", "tenant_id", "owner_id"],
            [
                "commerce_payment_refund.refund_id",
                "commerce_payment_refund.order_id",
                "commerce_payment_refund.tenant_id",
                "commerce_payment_refund.owner_id",
            ],
        ),
    )


class Subscription(Base):
    """维护发放或验单后开通的限时订阅；退款仅提前结束对应的那一条。"""

    __tablename__ = "commerce_subscription"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    source: Mapped[str] = mapped_column(String(40), default="sandbox_grant")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class EntitlementPlan(Base):
    """沙盒周期方案；由维护入口或受信验单创建，客户端不能直接发放。

    next_cycle 为下一待处理的零基周期。账户锁串行推进，周期 Operation 唯一键
    防止调度重复发放；边界基于最初开始日计算，月末不会逐月漂移。
    """

    __tablename__ = "commerce_entitlement_plan"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    subscription_id: Mapped[str] = mapped_column(String(36))
    points_per_cycle: Mapped[int] = mapped_column(BigInteger)
    months: Mapped[int] = mapped_column(Integer)
    next_cycle: Mapped[int] = mapped_column(Integer, default=0)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        CheckConstraint("points_per_cycle > 0 AND points_per_cycle <= 1152921504606846976"),
        CheckConstraint("months >= 1 AND months <= 12 AND next_cycle >= 0 AND next_cycle <= months"),
        CheckConstraint("status IN ('active','completed','cancelled')"),
    )


class ReferralCode(Base):
    """公开码目录：仅定位推荐人，主设置独立只读 RLS，不含账户私有数据。"""

    __tablename__ = "commerce_referral_code"
    code: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id"),)


class Referral(Base):
    __tablename__ = "commerce_referral"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36))
    invitee_id: Mapped[str] = mapped_column(String(36))
    inviter_id: Mapped[str] = mapped_column(String(36))
    inviter_tenant_id: Mapped[str] = mapped_column(String(36))
    reward: Mapped[int] = mapped_column(BigInteger)
    reward_claimed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        UniqueConstraint("tenant_id", "invitee_id"),
        CheckConstraint("invitee_id <> inviter_id AND reward >= 0"),
    )


class PrivateFile(Base):
    __tablename__ = "commerce_file"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(255))
    purpose: Mapped[str] = mapped_column(String(20))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    received_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    chunk_bytes: Mapped[int] = mapped_column(Integer, default=1048576)
    state: Mapped[str] = mapped_column(String(20), default="uploading")
    charged_as: Mapped[str] = mapped_column(String(20), default="reserved")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "owner_id"),
        CheckConstraint("size_bytes > 0 AND received_bytes >= 0 AND received_bytes <= size_bytes"),
    )


class Chunk(Base):
    __tablename__ = "commerce_chunk"
    file_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    index: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    storage_key: Mapped[str] = mapped_column(String(200))
    size_bytes: Mapped[int] = mapped_column(Integer)
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "tenant_id", "owner_id"],
            ["commerce_file.id", "commerce_file.tenant_id", "commerce_file.owner_id"],
        ),
        CheckConstraint('"index" >= 0'),
    )


class AudioProbe(Base):
    """真实PCM校验的最小不可变证据；无音频、分片路径或转写正文。

    由worker在文件IO事务外完成后写入；双权属复合外键阻止跨企业绑定。数据库
    只授SELECT/INSERT，已有证据不能被普通运行账号修改来降低收费时长。
    """

    __tablename__ = "commerce_audio_probe"
    file_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    manifest_digest: Mapped[str] = mapped_column(String(64))
    content_digest: Mapped[str] = mapped_column(String(64))
    duration_ms: Mapped[int] = mapped_column(Integer)
    validator: Mapped[str] = mapped_column(String(32))
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "tenant_id", "owner_id"],
            ["commerce_file.id", "commerce_file.tenant_id", "commerce_file.owner_id"],
        ),
        CheckConstraint("duration_ms > 0 AND duration_ms <= 86400000"),
    )
