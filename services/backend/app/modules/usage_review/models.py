"""只追加的核对回执；运营可读写入，不允许更新或删除历史。

每任务只能结案一次；幂等指纹绑定操作者、请求键、版本及核对依据。这里不存
问题、回答、密钥、供应商账单全文，只保留必要计量和受限外部依据编号。
"""

from datetime import datetime
from typing import Any
from uuid import uuid4
from sqlalchemy import JSON, DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base
from app.modules.chat.models import now


class UsageResolution(Base):
    __tablename__ = "chat_usage_resolution"
    __table_args__ = (UniqueConstraint("operator_id", "request_key"),)
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    id: Mapped[str] = mapped_column(String(36), unique=True, default=lambda: str(uuid4()))
    operator_id: Mapped[str] = mapped_column(String(36))
    request_key: Mapped[str] = mapped_column(String(100))
    fingerprint: Mapped[str] = mapped_column(String(64))
    receipt: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
