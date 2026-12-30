"""行动中心 HTTP 契约。身份、状态、时间和达成进度由服务端生成。"""

from datetime import date, datetime
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .domain import ActionStatus, Operation

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=36, pattern=r"^[a-zA-Z0-9_-]+$")]
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
Version = Annotated[int, Field(ge=1, le=2147483646)]


class ActionInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    request_key: ShortText

    @field_validator("*", mode="before")
    @classmethod
    def safe_text(cls, value: object) -> object:
        # 拒绝粘贴的非法字符，不在数据库报错时把履约凭证混进日志。
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("请移除文本中的空字符")
        return value

    @field_validator("due_date", mode="before", check_fields=False)
    @classmethod
    def calendar_day(cls, value: object) -> object:
        # 业务按自然日验收；不接受 Unix 时间戳或自动截断的时区日期时间。
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value)
        return value


class Dispatch(ActionInput):
    matter_id: Identifier
    matter_version: Version
    assignee_id: Identifier
    title: ShortText
    criteria: Text
    due_date: date
    confirmed: bool


class ActionUpdate(ActionInput):
    attachment_id: Identifier | None = None
    assignee_id: Identifier | None = None
    version: Version
    operation: Operation
    note: Text
    progress: int | None = Field(default=None, ge=1, le=99)
    evidence: Text | None = None
    due_date: date | None = None
    confirmed: bool | None = None


class Assignee(BaseModel):
    id: str
    label: str
    is_self: bool


class Assignees(BaseModel):
    items: list[Assignee]


class ActionSummary(BaseModel):
    id: str
    title: str
    matter_id: str
    matter_version: int
    assignee_id: str
    assignee_label: str
    dispatcher_id: str
    due_date: date
    progress: int
    status: ActionStatus
    version: int
    overdue: bool
    overdue_days: int
    assignee_active: bool
    is_dispatcher: bool
    is_assignee: bool
    updated_at: datetime


class Attachment(BaseModel):
    name: str
    size_bytes: int
    sha256: str


class HistoryEntry(BaseModel):
    attachment: Attachment | None
    previous_assignee_id: str | None
    new_assignee_id: str | None
    version: int
    operation: str
    actor_id: str
    note: str
    at: datetime
    status: ActionStatus
    progress: int
    due_date: date
    evidence: str | None


class ActionDetail(ActionSummary):
    criteria: str
    evidence: str | None
    history: list[HistoryEntry]


class ActionPage(BaseModel):
    items: list[ActionSummary]
    page: int
    page_size: int
    total: int


class ActionResponse(BaseModel):
    data: ActionDetail


class ActionPageResponse(BaseModel):
    data: ActionPage


class AssigneesResponse(BaseModel):
    data: Assignees
