"""本模块拥有的持久模型，主迁移导入本文件以注册共享 Base.metadata。

JSON 仅存有界、经 DTO/领域规则验证的业务载荷；权属、版本、状态、索引独立列。
历史版本不可修改。所有私有查询同时限定 tenant_id 与 owner_id；公司用空 owner
表示企业共享资料，只有 admin 可写。外键身份由 identity 公开服务校验，避免跨模块表耦合。
"""

from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base
from .domain import now


class RecordMixin:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Scope(Base):
    """稳定锁行：首次写用 ON CONFLICT 创建，后续 FOR UPDATE 锁到请求事务结束。

    所有同一所有者的写操作先取此锁，解决空表首次创建、选消息与删源竞争、
    重复请求和注销并发；公司单独使用企业共享锁，不跨作用域循环取锁。
    """

    __tablename__ = "workspace_scope"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class Profile(RecordMixin, Base):
    __tablename__ = "workspace_profile"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id"),)


class CompanyDraft(RecordMixin, Base):
    __tablename__ = "workspace_company_draft"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id"),)


class CompanyProfile(RecordMixin, Base):
    __tablename__ = "workspace_company_profile"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id"),)


class Conversation(RecordMixin, Base):
    __tablename__ = "workspace_conversation"


class Message(RecordMixin, Base):
    __tablename__ = "workspace_message"
    conversation_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(100), nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id", "conversation_id", "client_id"),)


class Memory(RecordMixin, Base):
    __tablename__ = "workspace_memory"


# 等值限定租户、本人及状态后，按更新时间从新到旧读取；同一时刻的记录
# 以唯一 ID 升序稳定跨页。混合方向不能由全升序索引倒扫得到。混入列在
# 映射后才属于本表，直接引用映射列让建表和 Alembic 比对共享相同的排序表达式。
Index(
    "ix_workspace_memory_scope_updated_id",
    Memory.tenant_id,
    Memory.owner_id,
    Memory.status,
    Memory.updated_at.desc(),
    Memory.id.asc(),
)


class Task(RecordMixin, Base):
    __tablename__ = "workspace_task"
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    request_key: Mapped[str] = mapped_column(String(100), nullable=False)
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id", "kind", "request_key"),)


class Share(RecordMixin, Base):
    __tablename__ = "workspace_share"
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)


class WatchSettings(RecordMixin, Base):
    __tablename__ = "workspace_watch_settings"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id"),)


class WatchTopic(RecordMixin, Base):
    __tablename__ = "workspace_watch_topic"


class Notification(RecordMixin, Base):
    __tablename__ = "workspace_notification"


class Consent(RecordMixin, Base):
    __tablename__ = "workspace_consent"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id"),)


class Feedback(RecordMixin, Base):
    __tablename__ = "workspace_feedback"


class Diagnostic(RecordMixin, Base):
    __tablename__ = "workspace_diagnostic"


class DeletionRequest(RecordMixin, Base):
    __tablename__ = "workspace_deletion_request"
    __table_args__ = (UniqueConstraint("tenant_id", "owner_id"),)


class Revision(RecordMixin, Base):
    """追加写审计快照；记忆删除保留 tombstone，不能恢复为有效召回内容。"""

    __tablename__ = "workspace_revision"
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(36), nullable=False)
    __table_args__ = (
        UniqueConstraint("resource_type", "resource_id", "version"),
        Index("ix_workspace_revision_scope", "tenant_id", "owner_id", "resource_id"),
    )


# 本人通知的同事务派生表须在测试/迁移元数据装配时显式注册；仅声明表，
# 不创建表、不读取秘密、不触发网络。避免首次入队才导入导致独立测试漏表。
from app.modules.notification_delivery import models as notification_models  # noqa: E402,F401
