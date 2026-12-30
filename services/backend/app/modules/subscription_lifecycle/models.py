"""生命周期自有表草案，需主整合迁移/RLS 后部署；本文件不启动建表。

只有沙盒计划和周期发放回执，不保存付款凭据或复制 commerce 余额。周期与
订阅以 tenant/owner 复合外键关联，业务唯一键在数据库作第二道幂等防线。
计划字段创建后冻结；取消保留审计，不删周期，不撤销已预留用量或历史流水。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base


class SubscriptionContract(Base):
    __tablename__ = "subscription_lifecycle_contract"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "owner_id"),
        UniqueConstraint("tenant_id", "owner_id", "enrollment_key"),
        CheckConstraint("months IN (1, 12) AND monthly_points > 0 AND monthly_points <= 1000000000"),
        CheckConstraint("state IN ('scheduled', 'active', 'expired', 'cancelled') AND version > 0"),
        CheckConstraint("ends_at > starts_at"),
        Index("ix_subscription_lifecycle_due", "tenant_id", "owner_id", "state", "next_due_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    enrollment_key: Mapped[str] = mapped_column(String(100))
    enrollment_fingerprint: Mapped[str] = mapped_column(String(64))
    enrollment_result: Mapped[dict[str, Any]] = mapped_column(JSON)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    months: Mapped[int] = mapped_column(Integer)
    monthly_points: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer, default=1)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executor: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancellation_key: Mapped[str | None] = mapped_column(String(100))
    cancellation_fingerprint: Mapped[str | None] = mapped_column(String(64))
    cancellation_result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_executor: Mapped[str | None] = mapped_column(String(100))
    cancellation_reason: Mapped[str | None] = mapped_column(String(500))


class SubscriptionCycle(Base):
    """每个订阅每月最多一行；账本批次回执为空只允许已错过的周期。"""

    __tablename__ = "subscription_lifecycle_cycle"
    __table_args__ = (
        ForeignKeyConstraint(
            ["subscription_id", "tenant_id", "owner_id"],
            [
                "subscription_lifecycle_contract.id",
                "subscription_lifecycle_contract.tenant_id",
                "subscription_lifecycle_contract.owner_id",
            ],
        ),
        CheckConstraint("period_index >= 0 AND period_index < 12 AND points > 0"),
        CheckConstraint("ends_at > starts_at"),
        CheckConstraint(
            "(state = 'granted' AND batch_id IS NOT NULL) OR (state = 'skipped' AND batch_id IS NULL)"
        ),
    )

    subscription_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    period_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    points: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(16))
    batch_id: Mapped[str | None] = mapped_column(String(36))
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
