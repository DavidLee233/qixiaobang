"""平台级语义配置存储；每个固定用途最多一行，不归属任何企业。

迁移负责 FORCE RLS 及平台作用域策略。本模块不自行建表、不提交事务，
配置 JSON 只保存白名单非秘密参数，凭据沿用成熟密钥库存为独立密文列。
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class SemanticConfig(Base):
    __tablename__ = "semantic_config"

    purpose: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    encrypted_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    def __repr__(self) -> str:
        """ORM 排障也不得显示密文；显式实现而非 dataclass 专用 repr 参数。"""
        return f"SemanticConfig(purpose={self.purpose!r}, version={self.version!r}, enabled={self.enabled!r})"
