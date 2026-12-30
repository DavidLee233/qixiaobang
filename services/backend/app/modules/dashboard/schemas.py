"""统一各端的摘要白名单。故意不含账号、原始证据、备注、实绩或行动凭证。"""

from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel, field_validator

from app.modules.metrics.schemas import Health

Section = Literal["approvals", "overdue", "risks", "intelligence", "reviews"]


class Item(BaseModel):
    id: str
    title: str
    version: int
    status: Literal[
        "pending",
        "critical",
        "succeeded",
        "todo",
        "in_progress",
        "blocked",
        "pending_review",
        "draft",
        "not_started",
    ]
    updated_at: datetime
    due_date: date | None = None
    overdue_days: int | None = None
    period_end: date | None = None

    @field_validator("updated_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        # 合成 SQLite 回读无时区，按原存储的 UTC 恢复；客户端无需猜测服务器所在时区。
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


class Page(BaseModel):
    items: list[Item]
    page: int
    page_size: int
    total: int


class Overview(BaseModel):
    as_of: datetime
    business_date: date
    health: Health
    approvals: Page
    overdue: Page
    risks: Page
    intelligence: Page
    reviews: Page


class DashboardResponse(BaseModel):
    data: Overview


class DashboardPageResponse(BaseModel):
    data: Page
