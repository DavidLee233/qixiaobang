"""每种能力独占一行。草稿和生效值各有自己的密文列，便于独立轮换。

version 为任一变更的并发令牌，published_version 只随发布或停用变化。
从未发布时兼容原部署，停用后即使删除草稿密钥也不会回退到部署。
0028 仅授权平台作用域，运行角色不能删除记录或改主键。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base


class EvidenceConfig(Base):
    __tablename__ = "evidence_config"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    published_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    draft: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    published: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    draft_key: Mapped[str | None] = mapped_column(Text)
    published_key: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EvidenceCall(Base):
    """一条记录代表一个已提交的出站许可，不是厂商账单。

    业务步骤唯一键跨 UTC 日、跨配置版本防重发。日序号和累计已定价金额是
    只增快照：查最后一行即可判断下一次能否放行，不逐请求扫描整日历史。
    运行角色只可回写结果，不能改价、回退序号或清除已占预算。
    """

    __tablename__ = "evidence_call"
    __table_args__ = (
        UniqueConstraint("kind", "utc_day", "ordinal", name="uq_evidence_call_day"),
        Index("ix_evidence_call_active", "kind", "outcome", "lease_until"),
        Index("ix_evidence_scope_day", "kind", "utc_day", "scope_digest"),
        CheckConstraint(
            "(kind='ocr' AND origin='ocr' AND step BETWEEN 1 AND 96 AND published_version>0 "
            "AND scope_digest IS NOT NULL AND length(scope_digest)=64) OR "
            "(kind IN ('search','web','document') AND origin IN ('decision','intelligence') "
            "AND step BETWEEN 0 AND 12 AND published_version>=0 AND scope_digest IS NULL)",
            name="ck_evidence_route_step",
        ),
        CheckConstraint("outcome IN ('active','returned','uncertain')"),
        CheckConstraint("ordinal BETWEEN 1 AND 100000 AND cumulative_fen BETWEEN 0 AND 1000000000"),
        CheckConstraint("unit_cost_fen IS NULL OR unit_cost_fen BETWEEN 0 AND 1000000"),
    )

    origin: Mapped[str] = mapped_column(String(16), primary_key=True)
    # 只用于 OCR 按企业计数；平台聚合接口不返回此列。
    scope_digest: Mapped[str | None] = mapped_column(String(64))
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    step: Mapped[int] = mapped_column(Integer, primary_key=True)
    utc_day: Mapped[str] = mapped_column(String(10), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    published_version: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_cost_fen: Mapped[int | None] = mapped_column(Integer)
    cumulative_fen: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
