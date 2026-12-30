"""综合评价的输入与输出白名单。只有整体实绩由人填写，行动清单、差值与达标均由服务器给出。"""

from datetime import date
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.modules.actions.domain import ActionStatus
from app.modules.reviews.domain import Direction, NextStep, ReviewStatus

Short = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Number = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,12}(\.[0-9]{1,6})?$")]


class SaveSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    matter_version: int = Field(ge=1, le=2147483646)
    snapshot: Short
    version: int = Field(ge=0, le=2147483646)
    indicator: Short
    unit: str = Field(min_length=1, max_length=20)
    direction: Direction
    target: Number
    actual: Number
    period_start: date
    period_end: date
    source: Text
    analysis: Text
    next_step: NextStep
    confirmed: bool
    request_key: Short

    @field_validator("*", mode="before")
    @classmethod
    def safe_text(cls, value: object) -> object:
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("请移除空字符")
        return value

    @field_validator("period_start", "period_end", mode="before")
    @classmethod
    def calendar_day(cls, value: object) -> object:
        # 与单行动复盘同口径，仅将严格日历格式转为日期；拒绝时间戳和 ISO 周日期。
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value)
        return value


class MetricResult(BaseModel):
    version: int
    indicator: str
    unit: str
    direction: Direction
    target: str
    actual: str
    variance: str
    met: bool
    period_start: date
    period_end: date


class SummaryReview(MetricResult):
    status: ReviewStatus


class SummaryItem(BaseModel):
    action_id: str
    title: str
    status: ActionStatus
    progress: int
    review: SummaryReview | None


class SummaryEvaluation(MetricResult):
    stale: bool
    source: str
    analysis: str
    next_step: NextStep


class SummaryDetail(BaseModel):
    matter_id: str
    matter_version: int
    goal: str
    metric: str
    option_name: str
    snapshot: str
    total: int
    completed: int
    cancelled: int
    reviewed: int
    met_count: int
    items: list[SummaryItem]
    evaluation: SummaryEvaluation | None


class SummaryResponse(BaseModel):
    data: SummaryDetail
