"""只允许单独撰写共享版。禁止客户端自报身份、审核状态、使用次数或有效期。"""

from datetime import date
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from .domain import Operation, Status

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,36}$")]
Short = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Version = Annotated[int, Field(ge=1, le=2147483646)]


class Explicit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    confirmed: bool

    @field_validator("*", mode="before")
    @classmethod
    def safe(cls, v: object) -> object:
        if isinstance(v, str) and "\x00" in v:
            raise ValueError("请移除空字符")
        return v

    @field_validator("confirmed")
    @classmethod
    def confirm(cls, v: bool) -> bool:
        if not v:
            raise ValueError("请先确认此次操作及授权范围")
        return v


class Scoped(Explicit):
    # 空串有全企业/解除分配的特殊语义。禁止省略、空白或拼写自动修正导致扩大授权。
    department: str = Field(max_length=40)

    @field_validator("department", mode="before")
    @classmethod
    def exact(cls, v: object) -> object:
        if isinstance(v, str) and (v != v.strip() or not v.isprintable()):
            raise ValueError("请核对部门名称及首尾空格")
        return v


class Assign(Scoped):
    id: Identifier
    version: int = Field(ge=0, le=2147483646)


class Submit(Scoped):
    action_id: Identifier
    review_version: Version
    title: Short
    lesson: Text
    conditions: Text
    request_key: Short


class Handle(Explicit):
    operation: Operation
    version: Version
    note: str = Field(min_length=1, max_length=500)
    request_key: Short


class Lesson(BaseModel):
    id: str
    version: int
    title: str
    lesson: str
    conditions: str
    department: str
    valid_until: date
    status: Status
    is_owner: bool
    can_audit: bool
    can_revoke: bool
    note: str
    reuse_count: int
    reused: bool


class Result(BaseModel):
    data: Lesson


class Page(BaseModel):
    page: int
    page_size: int
    items: list[Lesson]
    total: int


class Listing(BaseModel):
    data: Page


class Member(BaseModel):
    id: str
    department: str
    version: int


class Members(BaseModel):
    items: list[Member]


class Directory(BaseModel):
    data: Members
