"""复盘版本只追加。每次改稿、确认或放弃均保留来源版本与操作者，禁止旧请求覆盖新稿。"""

from datetime import datetime
from typing import Any
from sqlalchemy import DateTime, ForeignKeyConstraint, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


class ReviewVersion(Base):
    """行动编号兼作复盘编号；以版本联合主键解决首次创建和多设备并发冲突。

    不存决策卡副本；按行动找回版本，访问时重新授权。仅人工确认的一版有
    memory_id，记忆删除不允许用历史请求再次创建。时间点使用 UTC。
    """

    __tablename__ = "business_review"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "action_id"], ["business_action.tenant_id", "business_action.id"]),
        UniqueConstraint("tenant_id", "owner_id", "request_key", name="uq_review_request"),
        UniqueConstraint("memory_id", name="uq_review_memory"),
    )
    action_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    action_version: Mapped[int]
    status: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    memory_id: Mapped[str | None] = mapped_column(String(36))
    request_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))
