"""经营指标协议。数值从入口到展示均使用十进制字符串，不接受 JSON 浮点、布尔或指数。"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Number = Annotated[str, StringConstraints(pattern=r"^-?[0-9]{1,12}(\.[0-9]{1,4})?$")]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,36}$")]
Version = Annotated[int, Field(ge=1, le=2147483646)]
Direction = Literal["at_least", "at_most"]
Impact = Literal["threat", "opportunity", "uncertain"]
Risk = Literal["healthy", "pending", "warning", "critical"]
Reason = Annotated[str, StringConstraints(min_length=1, max_length=300)]
Day = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    @field_validator("*", mode="before")
    @classmethod
    def safe(cls, v: object) -> object:
        if isinstance(v, str) and "\x00" in v:
            raise ValueError("输入包含空字符")
        return v


class Write(Input):
    request_key: str = Field(min_length=1, max_length=80)
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def confirm(cls, value: bool) -> bool:
        if not value:
            raise ValueError("需要本人确认")
        return value


class Values(Write):
    target: Number
    actual: Number | None
    threshold: Number
    source: str = Field(min_length=1, max_length=200)

    @field_validator("target", "actual", "threshold")
    @classmethod
    def canonical(cls, value: str | None) -> str | None:
        # 规范化后再做幂等摘要，避免 0、-0.00 或补齐小数位导致误冲突。
        if value is None:
            return None
        d = Decimal(value)
        return format(d.normalize(), "f") if d else "0"

    @model_validator(mode="after")
    def nonnegative(self) -> "Values":
        if Decimal(self.threshold) < 0:
            raise ValueError("预警阈值不能为负")
        return self


class Create(Values):
    name: str = Field(min_length=1, max_length=60)
    unit: str = Field(min_length=1, max_length=16)
    direction: Direction
    period_start: Day
    period_end: Day

    @model_validator(mode="after")
    def period(self) -> "Create":
        if date.fromisoformat(self.period_start) > date.fromisoformat(self.period_end):
            raise ValueError("期间起始日不能晚于截止日")
        return self


class Update(Values):
    version: Version


class Observation(Write):
    """来源系统只提供指定口径的实绩，不能覆盖企业目标或风险阈值。"""

    version: Version
    unit: str = Field(min_length=1, max_length=16)
    period_start: Day
    period_end: Day
    actual: Number
    source: str = Field(min_length=1, max_length=200)


class Analysis(Input):
    version: Version
    intelligence_id: Identifier
    intelligence_version: Version
    impact: Impact
    reason: Reason


class Generate(Write):
    version: Version
    intelligence_id: Identifier | None = None
    intelligence_version: Version | None = None
    impact: Impact | None = None
    reason: Reason | None = None

    @model_validator(mode="after")
    def scope(self) -> "Generate":
        # 禁止仅凭一段自述冒充已经成功采集、经本人核验的外部情报。
        fields = (self.intelligence_id, self.intelligence_version, self.impact, self.reason)
        if any(fields) and not all(fields):
            raise ValueError("请完整选择情报、版本、影响和依据")
        return self


class Row(BaseModel):
    id: str
    version: int
    name: str
    unit: str
    direction: Direction
    period_start: str
    period_end: str
    target: str
    actual: str | None
    threshold: str
    source: str
    gap: str | None
    risk: Risk
    recommendation: str


class Link(BaseModel):
    version: int
    matter_id: str
    matter_version: int
    status: str


class Detail(Row):
    history: list[Row]
    links: list[Link]


class Health(BaseModel):
    overall: Risk
    healthy: int
    warning: int
    critical: int
    pending: int


class Page(BaseModel):
    items: list[Row]
    total: int
    page: int
    page_size: int
    health: Health


class Insight(BaseModel):
    analysis: str
    recommendation: str


class DetailResponse(BaseModel):
    data: Detail


class PageResponse(BaseModel):
    data: Page


class LinkResponse(BaseModel):
    data: Link


class AnalysisResponse(BaseModel):
    data: Insight
