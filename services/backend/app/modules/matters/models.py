"""事项主记录、不可改写的版本、作者私有的来源边。

主记录只保存当前索引和授权，不缓存资料或方案正文。每次决策都绑定一份不可变
快照；仅编辑产生新的资料集合。复用 card_version 避免审批人读写作者的原件关系。
"""

from datetime import datetime
from typing import Any
from sqlalchemy import JSON, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


class Matter(Base):
    __tablename__ = "business_matter"
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "id", name="uq_matter_scope"),
        Index("ix_matter_owner", "tenant_id", "owner_id", "updated_at"),
        Index("ix_matter_inbox", "tenant_id", "approver_id", "updated_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(100))
    version: Mapped[int]
    card_version: Mapped[int]
    # 每次提交重新确定可见下界，防止同一人第二次被选中时看到先前草稿或其他批次。
    shared_from: Mapped[int | None]
    approver_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(20))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def parent() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", "owner_id", "matter_id"],
        ["business_matter.tenant_id", "business_matter.owner_id", "business_matter.id"],
        ondelete="CASCADE",
    )


class Revision(Base):
    __tablename__ = "business_revision"
    __table_args__ = (
        parent(),
        UniqueConstraint("tenant_id", "actor_id", "request_key", name="uq_matter_request"),
    )
    matter_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    actor_id: Mapped[str] = mapped_column(String(36))
    approver_id: Mapped[str | None] = mapped_column(String(36))
    card_version: Mapped[int]
    status: Mapped[str] = mapped_column(String(20))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    card: Mapped[dict[str, Any]] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(String(2000))
    selected_option_id: Mapped[str | None] = mapped_column(String(36))
    request_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))


class Link(Base):
    __tablename__ = "business_source"
    __table_args__ = (parent(), Index("ix_matter_source", "tenant_id", "owner_id", "kind", "source_id"))
    matter_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    card_version: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_version: Mapped[int]
    position: Mapped[int]
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
