"""复盘传输契约。客户端只能写观察结果和经验草案，不能自报达成、身份或记忆状态。"""

from datetime import date, datetime
import re
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from .domain import Direction, NextStep, ReviewStatus

Text = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Short = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Number = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,12}(\.[0-9]{1,6})?$")]
Version = Annotated[int, Field(ge=1, le=2147483646)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    request_key: Short

    @field_validator("*", mode="before")
    @classmethod
    def safe_text(cls, value: object) -> object:
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("请移除空字符")
        return value


class SaveReview(Request):
    action_version: Version
    version: int = Field(ge=0, le=2147483646)
    period_start: date
    period_end: date
    indicator: Short
    unit: str = Field(min_length=1, max_length=20)
    direction: Direction
    target: Number
    actual: Number
    source: Text
    deviation: Text
    cause: Text
    next_step: NextStep
    lesson: Text
    conditions: Text
    valid_until: date

    @field_validator("period_start", "period_end", "valid_until", mode="before")
    @classmethod
    def calendar_day(cls, value: object) -> object:
        # 不接受时间戳、截断时间点或 ISO 周日期；按北京日历自然日解释。
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value)
        return value


class ResolveReview(Request):
    version: Version
    confirmed: bool


class ReviewDetail(BaseModel):
    id: str
    version: int
    status: ReviewStatus
    created_at: datetime
    updated_at: datetime
    period_start: date
    period_end: date
    indicator: str
    unit: str
    direction: Direction
    target: str
    actual: str
    variance: str
    met: bool
    source: str
    deviation: str
    cause: str
    next_step: NextStep
    lesson: str
    conditions: str
    valid_until: date
    memory_id: str | None
    confirmed_by: str | None
    confirmed_at: datetime | None


class ReviewContext(BaseModel):
    action_id: str
    action_version: int
    matter_id: str
    matter_version: int
    goal: str
    metric: str
    option_name: str
    review: ReviewDetail | None


class ReviewResponse(BaseModel):
    data: ReviewContext
