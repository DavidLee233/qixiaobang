"""运行事实与有界派生索引；不保存问题、记忆正文、凭据或厂商响应。

每个父问答只有一次语义尝试。双权属及唯一键由数据库强制，所有写入还须
持workspace本人锁。向量属于敏感派生资料，不能经普通列表/匿名分享返回。
向量由双权属及来源主键定位；按页做精确余弦，24 条只限制单次出站。
"""

from datetime import datetime
from typing import Any
from uuid import uuid4
from sqlalchemy import CheckConstraint, DateTime, Index, Integer, JSON, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base
from app.modules.task_execution.domain import now


class SemanticRun(Base):
    __tablename__ = "semantic_memory_run"
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "parent_id"),
        CheckConstraint("status IN ('running','succeeded','failed','unknown')"),
        Index("ix_semantic_run_owner", "tenant_id", "owner_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    parent_id: Mapped[str] = mapped_column(String(36))
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="running")
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    result_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MemoryVector(Base):
    __tablename__ = "semantic_memory_vector"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_version: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(String(64))
    space: Mapped[str] = mapped_column(String(64))
    vector: Mapped[list[float]] = mapped_column(JSON)
    # 旧行允许无副本。按需投影以免维护、补建同时搬运原文和副本。
    packed: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    # PostgreSQL 触发器拥有该列；业务不读 ORM 中可能过期的属性，查询只用数据库当前值。
    vector_digest: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
