"""独立对话任务数据层；权属独立列并由强制RLS保护。

与workspace消息通过稳定ID关联，不跨模块私表建ORM关系。幂等键在企业、
所有者和会话内唯一；数据库唯一约束是应用锁之外的最后一道并发防线。
事件随任务同事务追加，序号在锁定任务后分配，轮询不丢终态、不重新计费。
"""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


class ChatRun(Base):
    __tablename__ = "chat_run"
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "conversation_id", "client_id"),
        UniqueConstraint("id", "tenant_id", "owner_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    conversation_id: Mapped[str] = mapped_column(String(36), index=True)
    message_id: Mapped[str] = mapped_column(String(36))
    client_id: Mapped[str] = mapped_column(String(100))
    content_digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="blocked")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChatEvent(Base):
    __tablename__ = "chat_event"
    __table_args__ = (UniqueConstraint("run_id", "sequence"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChatExecution(Base):
    """外发意图/用量记录；与公开任务分开，禁止从普通DTO返回配置或预算定位。

    queued任务即事务outbox事实，Celery仅唤醒。Key和原始Prompt不落此表；工作
    进程从仍授权的消息重建请求，失败结果使用固定错误码。未知用量保持None，
    不把零充作已确认用量；held预算必须人工核对，不能自动过期后重复消费。
    """

    __tablename__ = "chat_execution"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "tenant_id", "owner_id"], ["chat_run.id", "chat_run.tenant_id", "chat_run.owner_id"]
        ),
        CheckConstraint("reserved_tokens > 0"),
    )
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    owner_id: Mapped[str] = mapped_column(String(36), index=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    budget_id: Mapped[str] = mapped_column(String(36))
    quota_day: Mapped[str] = mapped_column(String(10))
    reserved_tokens: Mapped[int] = mapped_column(BigInteger)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    settled_points: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    usage_state: Mapped[str] = mapped_column(String(24), default="held")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChatQuota(Base):
    """平台每日token技术上限，只允许内部受信上下文访问，不是货币费用账本。"""

    __tablename__ = "chat_quota"
    __table_args__ = (CheckConstraint("reserved_tokens >= 0 AND used_tokens >= 0 AND review_count >= 0"),)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    reserved_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    used_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    review_count: Mapped[int] = mapped_column(Integer, default=0)


class ChatSourceQuota(Base):
    """独立记录一天内获得外部采集领取权的任务数；不是供应商确认用量。"""

    __tablename__ = "chat_source_quota"
    __table_args__ = (CheckConstraint("started_runs >= 0"),)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    started_runs: Mapped[int] = mapped_column(Integer, default=0)
