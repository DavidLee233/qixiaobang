"""登录域专有表。仅用盲索引匹配地址，不以昵称、旧用户名或资料字段推断绑定。"""

from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


class Contact(Base):
    __tablename__ = "identity_contacts"
    __table_args__ = (UniqueConstraint("user_id", "channel", name="uq_contact_slot"),)
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("identity_users.id"))
    channel: Mapped[str] = mapped_column(String(8))
    masked: Mapped[str] = mapped_column(String(128))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Challenge(Base):
    __tablename__ = "identity_challenges"
    slot: Mapped[str] = mapped_column(String(64), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(36))
    proof: Mapped[str] = mapped_column(String(64))
    delivered: Mapped[bool]
    attempts: Mapped[int]
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Limit(Base):
    __tablename__ = "identity_limits"
    bucket: Mapped[str] = mapped_column(String(64), primary_key=True)
    total: Mapped[int]
    expires: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ChannelConfig(Base):
    __tablename__ = "identity_channels"
    channel: Mapped[str] = mapped_column(String(8), primary_key=True)
    vendor: Mapped[str] = mapped_column(String(12))
    signature: Mapped[str] = mapped_column(String(100))
    template: Mapped[str] = mapped_column(String(100))
    app_id: Mapped[str] = mapped_column(String(32))
    credential: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool]
    daily_limit: Mapped[int]
    version: Mapped[int]
    updated_by: Mapped[str] = mapped_column(String(36))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
