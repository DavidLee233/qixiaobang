"""任务执行、事件判重与0025跨周期基线的私有ORM；导入不建表或迁移。

任务与 workspace 仅通过稳定 ID 关联，不读取其 ORM。租户和本人是独立列，
迁移必须启用并强制 RLS、授予最小 DML 权限；本机 SQLite 不证明这些权限。
正文来源不复制到意图；checkpoint 为有界转写，result 为有界结构化成果。
源删除/注销经公开执行用例清理派生正文/基线，保留最小幂等与账务事实。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base
from .domain import now


class ExecutionRun(Base):
    __tablename__ = "task_execution_run"
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "kind", "request_key"),
        UniqueConstraint("tenant_id", "owner_id", "id", name="uq_execution_baseline_owner"),
        CheckConstraint("version >= 1 AND attempt >= 0 AND attempt <= 3"),
        CheckConstraint(
            "status IN ('blocked','queued','running','succeeded','failed','cancelled','unknown')"
        ),
        Index("ix_task_execution_pending", "tenant_id", "owner_id", "status", "lease_until"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    request_key: Mapped[str] = mapped_column(String(100))
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    provider_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    dedupe_scope: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    attempt: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(32))
    fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retry_allowed: Mapped[bool] = mapped_column(Boolean)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched: Mapped[bool] = mapped_column(Boolean)
    usage_state: Mapped[str] = mapped_column(String(24))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    checkpoint: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class IntelligenceEvent(Base):
    """本人+主题范围下的稳定事件键；仅成功收尾同事务占用，取消/回滚不吞事件。"""

    __tablename__ = "task_execution_intelligence_event"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    scope: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class IntelligenceBaseline(Base):
    """本人授权口径下最新可靠观察；复合外键防止跨企业/本人指向执行记录。

    调用方持workspace本人锁，所有变更与终结同事务。这里只存必要网页引文，
    不保存私有背景或原网页全文；删源/撤权/注销须清除此派生副本。
    """

    __tablename__ = "task_execution_intelligence_baseline"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "task_id"],
            ["task_execution_run.tenant_id", "task_execution_run.owner_id", "task_execution_run.id"],
            name="fk_intelligence_baseline_owner",
        ),
        Index("ix_intelligence_baseline_task", "tenant_id", "owner_id", "task_id"),
    )
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    fact_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(36))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
