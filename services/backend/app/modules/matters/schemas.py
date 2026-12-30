"""限定可提交的结构与返回投影。禁收身份、时间、状态等服务端字段，禁止字符串真值冒充确认。"""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .domain import Kind, Outcome, Status

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")]
Title = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Note = Annotated[str, StringConstraints(max_length=2000)]
Version = Annotated[int, Field(ge=1, le=2147483646)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, str_max_length=2000)

    @field_validator("*", mode="before")
    @classmethod
    def safe_text(cls, value: object) -> object:
        # PostgreSQL 文本无法保存 NUL。粘贴带隐藏空字符的材料时在入口拒绝，
        # 避免数据库异常或静默删字改变决策依据。嵌套模型同样继承此规则。
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("文本包含空字符")
        return value


class Fact(Input):
    statement: str = Field(min_length=1, max_length=1000)
    source: str = Field(min_length=1, max_length=500)
    verified: bool = False


class Option(Input):
    id: Identifier
    name: Title
    benefit: Note = ""
    risk: Note = ""
    cost: Note = ""


class Source(Input):
    kind: Kind
    id: Identifier
    version: Version


class Card(Input):
    title: Title
    question: str = Field(min_length=1, max_length=2000)
    goal: str = Field(min_length=1, max_length=1000)
    facts: list[Fact] = Field(default_factory=list, max_length=12)
    assumptions: Note = ""
    gaps: Note = ""
    inference: Note = ""
    options: list[Option] = Field(default_factory=list, max_length=5)
    recommendation: Note = ""
    dissent: Note = ""
    next_step: Note = ""
    metric: Note = ""
    sources: list[Source] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def distinct_sources(self) -> "Card":
        if len({(s.kind, s.id) for s in self.sources}) != len(self.sources):
            raise ValueError("同一资料仅可选择一个版本")
        return self


class Create(Input):
    request_key: Title
    card: Card


class Change(Input):
    request_key: Title
    version: Version


class Edit(Change):
    card: Card


class Confirmation(Change):
    confirmed: bool

    @model_validator(mode="after")
    def affirmative(self) -> "Confirmation":
        if not self.confirmed:
            raise ValueError("需要本人确认")
        return self


class Submit(Confirmation):
    approver_id: Identifier


class Decide(Confirmation):
    outcome: Outcome
    reason: str = Field(min_length=1, max_length=2000)
    selected_option_id: Identifier | None = None

    @model_validator(mode="after")
    def selection(self) -> "Decide":
        if (self.outcome == "approved") != (self.selected_option_id is not None):
            raise ValueError("只在采纳时指定方案")
        return self


class Summary(BaseModel):
    id: str
    title: str
    status: Status
    version: int
    updated_at: datetime
    is_owner: bool
    can_decide: bool


class Event(BaseModel):
    version: int
    status: Status
    actor_id: str
    at: datetime
    reason: str | None
    selected_option_id: str | None


class Detail(Summary):
    card: Card
    approver_id: str | None
    selected_option_id: str | None
    reason: str | None
    history: list[Event]


class Page(BaseModel):
    items: list[Summary]
    page: int
    page_size: int
    total: int


class Approver(BaseModel):
    id: str
    label: str
    is_self: bool


class Approvers(BaseModel):
    items: list[Approver]


class MatterResponse(BaseModel):
    data: Detail


class MatterPageResponse(BaseModel):
    data: Page


class MatterApproversResponse(BaseModel):
    data: Approvers
