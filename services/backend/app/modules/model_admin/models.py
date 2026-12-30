"""平台控制面ORM，不归属单一企业；仅平台运营上下文可见。

密文与主密钥分离，所有公开序列化由显式DTO完成。诊断仅保存合成请求的
指标和受限错误码，不保存输入正文、模型正文、Key或原始上游响应。
"""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ModelProfile(Base):
    __tablename__ = "model_profile"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(80))
    vendor: Mapped[str] = mapped_column(String(30))
    protocol: Mapped[str] = mapped_column(String(30))
    base_url: Mapped[str] = mapped_column(String(500))
    model_id: Mapped[str] = mapped_column(String(160))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    output_limit_field: Mapped[str] = mapped_column(String(40))
    configured_tpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    configured_rpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=30)
    encrypted_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ModelControl(Base):
    __tablename__ = "model_control"
    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    default_profile_id: Mapped[str | None] = mapped_column(ForeignKey("model_profile.id"), nullable=True)


class ModelDiagnostic(Base):
    __tablename__ = "model_diagnostic"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    profile_id: Mapped[str] = mapped_column(ForeignKey("model_profile.id"))
    profile_version: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[str] = mapped_column(String(36))
    request_key: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(20))
    state: Mapped[str] = mapped_column(String(20))
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("actor_id", "request_key"),)


class ModelTaskRoute(Base):
    """平台按用途显式路由；只有配置保存，不会自动创建或执行收费任务。

    单例control锁串行化路由与配置禁用，version供管理员乐观并发检查。
    任务快照另外冻结本行版本和目标版本，在途任务不静默切换厂商。
    """

    __tablename__ = "model_task_route"
    purpose: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    profile_id: Mapped[str | None] = mapped_column(ForeignKey("model_profile.id"), nullable=True)


class ModelAudit(Base):
    __tablename__ = "model_audit"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    actor_id: Mapped[str] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(40))
    target_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
