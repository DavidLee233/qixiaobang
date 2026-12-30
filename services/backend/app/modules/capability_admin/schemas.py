"""后台对接 DTO：禁止额外输入，输出字段白名单不泄漏 ORM 或未审内容。"""

from typing import Any, Generic, Literal, TypeVar
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VersionInput(Input):
    version: int = Field(ge=1, strict=True)


class SkillContent(Input):
    plain_prompt: str = Field(min_length=1, max_length=24000)


class SkillCreate(SkillContent):
    slug: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,99}$")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)


class SkillDraft(SkillContent):
    version: int = Field(ge=1, strict=True)


class ToolInput(Input):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{0,99}$")
    description: str = Field(min_length=1, max_length=2000)
    read_only: Literal[True]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]

    @field_validator("read_only", mode="before")
    @classmethod
    def only_true(cls, value: Any) -> Any:
        if value is not True:
            raise ValueError("read_only must be true")
        return value


class McpContent(Input):
    connector_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,99}$")
    tools: list[ToolInput] = Field(min_length=1, max_length=20)


class McpCreate(McpContent):
    slug: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,99}$")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)


class McpDraft(McpContent):
    version: int = Field(ge=1, strict=True)


class DisableInput(VersionInput):
    reason: str = Field(min_length=1, max_length=2000)


class ReviewInput(DisableInput):
    decision: Literal["approve", "reject"]


class SettingInput(Input):
    version: int = Field(ge=0, strict=True)
    enabled: StrictBool
    revision: int | None = Field(default=None, ge=1, strict=True)


class CapabilityView(BaseModel):
    id: str
    kind: Literal["skill", "mcp"]
    slug: str
    title: str
    description: str
    status: Literal["draft", "published", "approved", "disabled"]
    version: int
    latest_revision: int
    active_revision: int | None
    revocation_version: int
    created_by: str
    updated_by: str
    created_at: str
    updated_at: str
    enabled: bool | None = None
    selected_revision: int | None = None
    setting_version: int | None = None
    available: bool | None = None
    execution_enabled: bool | None = None


class RevisionView(BaseModel):
    capability_id: str
    revision: int
    state: Literal["draft", "pending", "published", "approved", "rejected"]
    author_id: str
    content_hash: str
    created_at: str
    published_at: str | None
    reviewed_by: str | None
    review_reason: str | None
    catalog_version: int
    plain_prompt: str | None = None
    connector_key: str | None = None
    tools: list[ToolInput] | None = None


class SettingView(BaseModel):
    tenant_id: str
    capability_id: str
    enabled: bool
    selected_revision: int | None
    version: int
    updated_by: str
    updated_at: str
    execution_enabled: Literal[False] = False


class AuditView(BaseModel):
    id: str
    tenant_id: str
    capability_id: str
    revision: int | None
    actor_id: str
    action: str
    reason: str
    created_at: str


class AccessView(BaseModel):
    is_platform_admin: bool
    is_company_admin: bool
    mcp_execution_enabled: Literal[False] = False


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


class Envelope(BaseModel, Generic[T]):
    data: T


def public_revision(row: dict[str, Any]) -> dict[str, Any]:
    """展开经白名单校验的正文；响应模型再次限制可对外字段。"""
    return {**{key: value for key, value in row.items() if key != "content"}, **row["content"]}
