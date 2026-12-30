"""阶段预留与最小计量事实，不复制原文、转写或API Key。

每次有可能外发的阶段各有独立账本预算ID；会议先原子预留转写和纪要上界。
租约许可与持久任务同事务更新，回执只追加。平台技术池与用户钱账职责分开。
"""

from datetime import datetime
from typing import Any
from uuid import uuid4
from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base
from app.modules.task_execution.domain import now


class TaskCharge(Base):
    __tablename__ = "task_usage_charge"
    __table_args__ = (
        UniqueConstraint("lease_token"),
        CheckConstraint("version >= 1 AND reserved_units > 0 AND reserved_points > 0"),
        CheckConstraint("unit IN ('token','audio_ms','request')"),
        CheckConstraint("state IN ('held','dispatched','review','settled','released')"),
        Index("ix_task_usage_owner", "tenant_id", "owner_id", "task_id", "stage"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    task_id: Mapped[str] = mapped_column(String(36))
    stage: Mapped[str] = mapped_column(String(24))
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    budget_id: Mapped[str] = mapped_column(String(36))
    unit: Mapped[str] = mapped_column(String(16))
    quota_day: Mapped[str] = mapped_column(String(10))
    reserved_units: Mapped[int] = mapped_column(BigInteger)
    reserved_points: Mapped[int] = mapped_column(BigInteger)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(24), default="held")
    version: Mapped[int] = mapped_column(Integer, default=1)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    audio_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    request_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    settled_points: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class TaskQuota(Base):
    """仅内部平台作用域读写；缺用量保留预留且暂停相同单位的新出站。"""

    __tablename__ = "task_usage_quota"
    __table_args__ = (CheckConstraint("reserved_units >= 0 AND used_units >= 0 AND review_count >= 0"),)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    unit: Mapped[str] = mapped_column(String(16), primary_key=True)
    reserved_units: Mapped[int] = mapped_column(BigInteger, default=0)
    used_units: Mapped[int] = mapped_column(BigInteger, default=0)
    review_count: Mapped[int] = mapped_column(Integer, default=0)


class TaskResolution(Base):
    """每阶段仅一次结案；同运营幂等键不能跨阶段复用，不存外部账单全文。"""

    __tablename__ = "task_usage_resolution"
    __table_args__ = (UniqueConstraint("operator_id", "request_key"),)
    charge_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    id: Mapped[str] = mapped_column(String(36), unique=True, default=lambda: str(uuid4()))
    operator_id: Mapped[str] = mapped_column(String(36))
    request_key: Mapped[str] = mapped_column(String(100))
    fingerprint: Mapped[str] = mapped_column(String(64))
    receipt: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
