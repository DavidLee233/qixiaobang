"""企业经验独立存储。个人复盘只提供提交资格和期限，阅读共享版不继承原件权限。"""

from datetime import datetime, date
from sqlalchemy import DateTime, String, UniqueConstraint, ForeignKeyConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


class Department(Base):
    """单企业内每名成员一项当前归属；解除后保留版本，防止旧设备覆盖新分配。"""

    __tablename__ = "lesson_department"
    __table_args__ = (Index("ix_lesson_department", "tenant_id", "department"),)
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    department: Mapped[str] = mapped_column(String(40))
    version: Mapped[int] = mapped_column()
    assigned_by: Mapped[str] = mapped_column(String(36))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __mapper_args__ = {"version_id_col": version}


class Publication(Base):
    """范围、来源与脱敏正文发布后不可编辑。仅允许状态迁移；同一来源同一范围只允许一项在审或已发布。"""

    __tablename__ = "business_lesson"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_lesson_scope"),
        UniqueConstraint("tenant_id", "active_action", "department", name="uq_lesson_active"),
        Index("ix_lesson_library", "tenant_id", "status", "department", "valid_until"),
        Index("ix_lesson_mine", "tenant_id", "owner_id", "updated_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    action_id: Mapped[str] = mapped_column(String(36))
    review_version: Mapped[int]
    active_action: Mapped[str | None] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(100))
    lesson: Mapped[str] = mapped_column(String(1000))
    conditions: Mapped[str] = mapped_column(String(1000))
    department: Mapped[str] = mapped_column(String(40))
    valid_until: Mapped[date]
    version: Mapped[int] = mapped_column()
    status: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    __mapper_args__ = {"version_id_col": version}


class Event(Base):
    """操作、用途及请求指纹按主体隔离。复用不增加发布版本，避免读者相互制造冲突。"""

    __tablename__ = "lesson_event"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "lesson_id"],
            ["business_lesson.tenant_id", "business_lesson.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "actor_id", "request_key", name="uq_lesson_request"),
        UniqueConstraint("tenant_id", "actor_id", "used_lesson", name="uq_lesson_once"),
        UniqueConstraint("tenant_id", "lesson_id", "id", name="uq_lesson_event"),
        Index("ix_lesson_history", "tenant_id", "lesson_id", "version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    actor_id: Mapped[str] = mapped_column(String(36))
    lesson_id: Mapped[str] = mapped_column(String(36))
    used_lesson: Mapped[str | None] = mapped_column(String(36))
    operation: Mapped[str] = mapped_column(String(12))
    version: Mapped[int]
    note: Mapped[str] = mapped_column(String(500))
    request_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UseMark(Base):
    """向读者只开放匿名计数标记。注销删除用途记录时随外键级联移除，避免泄露复用人和用途。"""

    __tablename__ = "lesson_use_mark"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "lesson_id", "id"],
            ["lesson_event.tenant_id", "lesson_event.lesson_id", "lesson_event.id"],
            ondelete="CASCADE",
        ),
        Index("ix_lesson_count", "tenant_id", "lesson_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    lesson_id: Mapped[str] = mapped_column(String(36))
