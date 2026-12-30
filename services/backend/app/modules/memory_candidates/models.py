"""候选任务与生命周期元数据；不存完整输入，pending 只存经核验的单条事实。

本人 scope 锁串行化所有写操作，唯一键作为最后一道幂等防线。来源/授权版本
冻结后不能随旧任务重新获取授权；终态保留指纹用于拒绝和去重，不支持删除重跑。
"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    CheckConstraint,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


class MemoryCandidate(Base):
    __tablename__ = "memory_candidate"
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "message_id", "source_version"),
        UniqueConstraint("id", "tenant_id", "owner_id", name="uq_memory_candidate_identity"),
        CheckConstraint("version >= 1 AND source_version >= 1"),
        CheckConstraint("mode IN ('review', 'automatic') AND owner_id <> ''"),
        CheckConstraint(
            "status IN ('queued','pending','accepted','rejected','unsupported','suppressed','stale')"
        ),
        Index("ix_memory_candidate_scope_status", "tenant_id", "owner_id", "status", "created_at"),
        Index("ix_memory_candidate_fact", "tenant_id", "owner_id", "fingerprint"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    authorization: Mapped[str] = mapped_column(String(200), nullable=False)
    settings_stamp: Mapped[str] = mapped_column(String(200), nullable=False)
    mode: Mapped[str] = mapped_column(String(20), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    fact: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    memory_id: Mapped[str | None] = mapped_column(String(36))
    reason: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class MemoryModelRun(Base):
    """独立收费领取事实；与候选一对一，不把可重复本地 queued 当作发送许可。

    id 使用候选稳定 UUID，复合外键阻止跨企业/跨本人伪造绑定。只保存版本、
    指纹、租约和费用态；原文/Prompt/Key/模型原始响应均不持久化。即使账号
    注销仍保留最低收费证据，正文继续由候选/工作区自己的清理规则处理。
    """

    __tablename__ = "memory_model_run"
    __table_args__ = (
        ForeignKeyConstraint(
            ["id", "tenant_id", "owner_id"],
            ["memory_candidate.id", "memory_candidate.tenant_id", "memory_candidate.owner_id"],
        ),
        UniqueConstraint("lease_token"),
        CheckConstraint("version >= 1 AND candidate_version >= 1 AND owner_id <> ''"),
        CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled','unknown')"),
        Index("ix_memory_model_pending", "tenant_id", "owner_id", "status", "lease_until"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    candidate_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    usage_state: Mapped[str] = mapped_column(String(20), default="not_sent", nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
