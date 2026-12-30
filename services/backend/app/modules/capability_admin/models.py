"""本模块四张独立表；不外键引用或修改既有业务表。

目录是并发聚合根；版本正文发布/提交后不可编辑，企业选择锁定具体修订号。
审计只追加且不记录模板全文、密钥或业务材料。所有时间以 UTC 记录。
"""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


class Capability(Base):
    __tablename__ = "capability_catalog"
    __table_args__ = (
        UniqueConstraint("kind", "slug"),
        CheckConstraint("kind IN ('skill','mcp')"),
        CheckConstraint("status IN ('draft','published','approved','disabled')"),
        CheckConstraint("version >= 1 AND latest_revision >= 1 AND revocation_version >= 0"),
        CheckConstraint(
            "active_revision IS NULL OR (active_revision >= 1 AND active_revision <= latest_revision)"
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    kind: Mapped[str] = mapped_column(String(10))
    slug: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(2000))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    version: Mapped[int] = mapped_column(Integer, default=1)
    latest_revision: Mapped[int] = mapped_column(Integer, default=1)
    active_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 平台停用代次独立于目录版本，避免停用后重发同一版本使旧执行快照复活。
    revocation_version: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(36))
    updated_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CapabilityRevision(Base):
    __tablename__ = "capability_revision"
    __table_args__ = (
        CheckConstraint("revision >= 1"),
        CheckConstraint("state IN ('draft','pending','published','approved','rejected')"),
    )
    capability_id: Mapped[str] = mapped_column(ForeignKey("capability_catalog.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    state: Mapped[str] = mapped_column(String(20), default="draft")
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    author_id: Mapped[str] = mapped_column(String(36))
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    review_reason: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class CapabilitySetting(Base):
    __tablename__ = "capability_company_setting"
    __table_args__ = (
        ForeignKeyConstraint(
            ["capability_id", "selected_revision"],
            ["capability_revision.capability_id", "capability_revision.revision"],
        ),
        CheckConstraint("version >= 1"),
        CheckConstraint("NOT enabled OR selected_revision IS NOT NULL"),
    )
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    capability_id: Mapped[str] = mapped_column(ForeignKey("capability_catalog.id"), primary_key=True)
    selected_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(36))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class CapabilityAudit(Base):
    __tablename__ = "capability_audit"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), default="")
    capability_id: Mapped[str] = mapped_column(ForeignKey("capability_catalog.id"))
    revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actor_id: Mapped[str] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(String(2000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
