"""综合评价按决定版本追加，保留原始评价和当时核对的行动快照指纹。"""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base


class SummaryVersion(Base):
    """同一事项重新批准后独立编号。联合主键防止并发首评、重评覆盖已提交的版本。

    与行动一样，事项是跨模块逻辑引用，读取必须重新验证当次批准。只存人工填写
    的整体指标和服务端计算结果，不复制原卡、执行凭证、单项经验或行动列表。
    """

    __tablename__ = "business_summary"
    __table_args__ = (
        UniqueConstraint("tenant_id", "owner_id", "request_key", name="uq_summary_request"),
        CheckConstraint("matter_version > 0 AND version > 0"),
    )

    matter_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    matter_version: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    snapshot: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    request_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))
