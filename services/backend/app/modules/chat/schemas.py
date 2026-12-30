"""外部DTO严格限制字段、类型和长度，不能由App指定状态/租户/答案。"""

from typing import Any, Literal
from datetime import datetime
import re
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Recipient(BaseModel):
    """外发确认只回传展示代号和目录摘要，不能通过此处注入网址或密钥。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    stamp: str = Field(pattern=r"^[0-9a-f]{64}$")


class DecisionSourcesInput(BaseModel):
    """独立的外发意图；不从正文、历史、企业检索或模型输出派生搜索词。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    public_query: str | None = Field(default=None, min_length=1, max_length=160)
    read_web: bool = False
    document_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    confirm_external: bool
    search_recipient: Recipient | None = None
    document_recipient: Recipient | None = None

    @model_validator(mode="after")
    def selected(self) -> "DecisionSourcesInput":
        if not self.confirm_external or not (self.public_query or self.document_id):
            raise ValueError("请选择外部资料并确认发送")
        if self.read_web and not self.public_query:
            raise ValueError("读取网页前需单独提供公开关键词")
        if (self.search_recipient and not self.public_query) or (
            self.document_recipient and not self.document_id
        ):
            raise ValueError("未选择的资料无需确认接收方")
        if self.public_query is not None:
            query = self.public_query.strip()
            if not query or re.search(r"[:：][/／]{2}|@|[\x00-\x1f\x7f]", self.public_query):
                raise ValueError("公开关键词不接受网址、邮箱或换行")
            self.public_query = query
        return self


class CreateRun(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    content: str = Field(min_length=1, max_length=20000, pattern=r"\S")
    client_id: str = Field(min_length=1, max_length=100, pattern=r"\S")
    use_knowledge: bool = False
    use_company_profile: bool = False
    use_memories: bool = False
    stream: bool = False
    semantic_memories: bool = False

    @model_validator(mode="after")
    def semantic_scope(self) -> "CreateRun":
        if self.semantic_memories and not self.use_memories:
            raise ValueError("语义检索须同时选择本人已确认记忆")
        return self

    skill_id: str = Field(
        default="general",
        pattern=r"^(?:general|pricing|cashflow|capability:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[1-9][0-9]{0,8})$",
    )
    sources: DecisionSourcesInput | None = None


class EvidenceView(BaseModel):
    label: str
    source_id: str
    version: int
    title: str
    locator: str
    kind: str | None = None
    url: str | None = None
    fetched_at: datetime | None = None


class SourceStatus(BaseModel):
    search: Literal["not_requested", "pending", "completed", "no_results", "failed", "stopped"]
    web: Literal["not_requested", "pending", "read", "summary_only", "stopped"]
    document: Literal["not_requested", "pending", "processing", "parsed", "failed", "stopped"]


class SourceSettings(BaseModel):
    search: bool
    web: bool
    document: bool
    search_recipient: Recipient | None = Field(default=None, exclude_if=lambda v: v is None)
    document_recipient: Recipient | None = Field(default=None, exclude_if=lambda v: v is None)


class SourceSettingsEnvelope(BaseModel):
    data: SourceSettings


class RunView(BaseModel):
    id: str
    conversation_id: str
    message_id: str
    status: str
    error_code: str | None
    answer: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    evidence: list[EvidenceView] = Field(default_factory=list)
    source_status: SourceStatus | None = None


class RunEnvelope(BaseModel):
    data: RunView


class RunPage(BaseModel):
    items: list[RunView]
    page: int
    page_size: int


class RunsEnvelope(BaseModel):
    data: RunPage


class EventView(BaseModel):
    sequence: int
    status: str
    created_at: datetime


class EventPage(BaseModel):
    items: list[EventView]
    next_after: int


class EventsEnvelope(BaseModel):
    data: EventPage


class UsageView(BaseModel):
    state: str
    input_tokens: int | None
    output_tokens: int | None
    reserved_points: int
    settled_points: int | None
    prompt_version: str | None
    pricing_version: str | None


class UsageEnvelope(BaseModel):
    data: UsageView


def public_run(row: dict[str, Any]) -> dict[str, Any]:
    """显式输出白名单；内容摘要、权属和内部幂等字段不进入响应。"""
    return RunView.model_validate(row).model_dump()
