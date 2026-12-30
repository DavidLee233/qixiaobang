"""企业指标只追加版本。指标本身是企业资产，不复制私有情报、个人账号或草稿内容。"""

from datetime import datetime
from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base


class Metric(Base):
    __tablename__ = "business_metric"
    __table_args__ = (
        UniqueConstraint("tenant_id", "intent", name="uq_metric_intent"),
        Index(
            "uq_metric_period",
            "tenant_id",
            "series",
            "period_start",
            "period_end",
            unique=True,
            postgresql_where=text("version = 1"),
            sqlite_where=text("version = 1"),
        ),
        CheckConstraint("version > 0 AND period_start <= period_end"),
        CheckConstraint("risk IN ('healthy','warning','critical','pending')"),
        CheckConstraint("direction IN ('at_least','at_most')"),
    )
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    # series 仅用于同企同名分组；十进制与日期用规范串，避免 SQLite 隐式浮点转换。
    series: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(60))
    unit: Mapped[str] = mapped_column(String(16))
    direction: Mapped[str] = mapped_column(String(12))
    period_start: Mapped[str] = mapped_column(String(10))
    period_end: Mapped[str] = mapped_column(String(10))
    target: Mapped[str] = mapped_column(String(18))
    actual: Mapped[str | None] = mapped_column(String(18))
    threshold: Mapped[str] = mapped_column(String(18))
    source: Mapped[str] = mapped_column(String(200))
    risk: Mapped[str] = mapped_column(String(12))
    intent: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Origin(Base):
    """仅作者可见。注销时随原事项级联；对同一事实版本重复操作不得新建第二张卡。"""

    __tablename__ = "metric_origin"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "id", "version"],
            ["business_metric.tenant_id", "business_metric.id", "business_metric.version"],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_id", "matter_id"],
            ["business_matter.tenant_id", "business_matter.owner_id", "business_matter.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "intent", name="uq_metric_origin_intent"),
        UniqueConstraint("matter_id", name="uq_metric_origin_matter"),
    )
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    matter_id: Mapped[str] = mapped_column(String(36))
    intent: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
