"""私有设备、投递与尝试事实；正文和原始回调均不落库。

设备令牌加密，API 不序列化密文/摘要；投递冻结设备版本，换令牌不接管旧意图。
复合外键及强制 RLS 双重约束同租户/所有者，索引服务按本人有界扫描。
"""

from datetime import datetime
from uuid import uuid4
from sqlalchemy import DateTime, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base
from .domain import now


class OwnerRow:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Device(OwnerRow, Base):
    __tablename__ = "notification_device"
    installation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    token_ciphertext: Mapped[str] = mapped_column(String(8192), nullable=False, default="")
    token_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "installation_id", name="uq_notification_installation"),
        UniqueConstraint("tenant_id", "owner_id", "id", name="uq_notification_device_owner"),
    )


class Delivery(OwnerRow, Base):
    __tablename__ = "notification_delivery"
    notification_id: Mapped[str] = mapped_column(String(36), nullable=False)
    device_id: Mapped[str] = mapped_column(String(36), nullable=False)
    device_version: Mapped[int] = mapped_column(Integer, nullable=False)
    authorization_stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_id: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(String(32))
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "owner_id", "notification_id", "device_id", name="uq_notification_delivery"
        ),
        UniqueConstraint("tenant_id", "owner_id", "id", name="uq_notification_delivery_owner"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "device_id"],
            ["notification_device.tenant_id", "notification_device.owner_id", "notification_device.id"],
        ),
        Index("ix_notification_due", "tenant_id", "owner_id", "state", "next_attempt_at"),
    )


class Attempt(OwnerRow, Base):
    __tablename__ = "notification_attempt"
    delivery_id: Mapped[str] = mapped_column(String(36), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="sending")
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "delivery_id", "number", name="uq_notification_attempt"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "delivery_id"],
            ["notification_delivery.tenant_id", "notification_delivery.owner_id", "notification_delivery.id"],
        ),
    )


class Receipt(OwnerRow, Base):
    __tablename__ = "notification_receipt"
    delivery_id: Mapped[str] = mapped_column(String(36), nullable=False)
    device_id: Mapped[str] = mapped_column(String(36), nullable=False)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "event_id", name="uq_notification_receipt_event"),
        UniqueConstraint(
            "tenant_id", "owner_id", "delivery_id", "state", name="uq_notification_receipt_state"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "delivery_id"],
            ["notification_delivery.tenant_id", "notification_delivery.owner_id", "notification_delivery.id"],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "device_id"],
            ["notification_device.tenant_id", "notification_device.owner_id", "notification_device.id"],
        ),
    )


class ReceiptEvent(OwnerRow, Base):
    """已确认事件号的不可转移绑定；状态事实仍只在Receipt保留两类。

    客户端丢失响应后可重用事件号；换号重复事件也必须持久绑定，否则服务端
    确认过的编号会被转用于另一个投递。应用持本人锁并限每投递64个事件。
    """

    __tablename__ = "notification_receipt_event"
    delivery_id: Mapped[str] = mapped_column(String(36), nullable=False)
    device_id: Mapped[str] = mapped_column(String(36), nullable=False)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "event_id", name="uq_notification_receipt_binding"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "delivery_id"],
            ["notification_delivery.tenant_id", "notification_delivery.owner_id", "notification_delivery.id"],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "device_id"],
            ["notification_device.tenant_id", "notification_device.owner_id", "notification_device.id"],
        ),
    )
