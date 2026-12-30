"""自动情报私有表；运行身份只通过双权属RLS访问，SQL封装在仓储。

意图含固定公开查询，证据含有界公开网页摘录；账号清理抹正文，保留最少执行
事实防止重投。复合外键防止跨企业/所有者挂接，版本CAS与scope锁共同防并发。
"""

from datetime import datetime
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base
from .domain import now


class AutoSchedule(Base):
    __tablename__ = "intelligence_auto_schedule"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean)
    interval_hours: Mapped[int] = mapped_column(Integer)
    queries: Mapped[list[str]] = mapped_column(JSON)
    authorization_stamp: Mapped[str] = mapped_column(String(64))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attention: Mapped[str | None] = mapped_column(String(64), nullable=True)
    __table_args__ = (CheckConstraint("version > 0 AND interval_hours BETWEEN 1 AND 168"),)


class AutoScan(Base):
    __tablename__ = "intelligence_auto_scan"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    schedule_version: Mapped[int] = mapped_column(Integer)
    slot_key: Mapped[str] = mapped_column(String(100))
    authorization_stamp: Mapped[str] = mapped_column(String(64))
    config_stamp: Mapped[str] = mapped_column(String(64))
    queries: Mapped[list[str]] = mapped_column(JSON)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched: Mapped[bool] = mapped_column(Boolean, default=False)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    source_count: Mapped[int] = mapped_column(Integer, default=0)
    task_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "owner_id"),
        UniqueConstraint("tenant_id", "owner_id", "slot_key"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id"],
            ["intelligence_auto_schedule.tenant_id", "intelligence_auto_schedule.owner_id"],
        ),
        CheckConstraint(
            "version > 0 AND schedule_version > 0 AND requests BETWEEN 0 AND 6 AND source_count BETWEEN 0 AND 3"
        ),
        CheckConstraint(
            "status IN ('queued','running','enqueued','empty','blocked','failed','unknown','cancelled')"
        ),
        Index("ix_auto_scan_owner_created", "tenant_id", "owner_id", "created_at", "id"),
    )


class AutoEvidence(Base):
    __tablename__ = "intelligence_auto_evidence"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    scan_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(512))
    content: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fingerprint: Mapped[str] = mapped_column(String(128))
    __table_args__ = (
        ForeignKeyConstraint(
            ["scan_id", "tenant_id", "owner_id"],
            [
                "intelligence_auto_scan.id",
                "intelligence_auto_scan.tenant_id",
                "intelligence_auto_scan.owner_id",
            ],
        ),
        Index("ix_auto_evidence_owner_scan", "tenant_id", "owner_id", "scan_id"),
    )
