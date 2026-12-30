"""严格输入 DTO；tenant/owner/author、状态和散列只能由认证主体及用例派生。"""

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .domain import MAX_BYTES, KnowledgeError, utf8_size


class MaterialInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=120, pattern=r"\S")
    content: str = Field(min_length=1, max_length=MAX_BYTES, pattern=r"\S")
    kind: Literal["txt", "md"]
    confirmed: bool

    @field_validator("title", "content")
    @classmethod
    def valid_utf8(cls, value: str) -> str:
        try:
            size = utf8_size(value)
        except KnowledgeError:
            raise ValueError("必须为有效 UTF-8 文本") from None
        if size > MAX_BYTES or "\x00" in value:
            raise ValueError("文本不得超过 200 KiB 或含空字符")
        return value


class CreateDocument(MaterialInput):
    scope: Literal["private", "company"]


class EditDocument(MaterialInput):
    version: int = Field(ge=1)


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=1, max_length=200, pattern=r"\S")
    limit: int = Field(default=5, ge=1, le=8)


class DocumentSummary(BaseModel):
    id: str
    owner_id: str
    author_id: str
    scope: Literal["private", "company"]
    title: str
    kind: Literal["txt", "md"]
    status: Literal["active", "inactive"]
    version: int
    fingerprint: str
    created_at: datetime
    updated_at: datetime


class DocumentView(DocumentSummary):
    content: str


class DocumentEnvelope(BaseModel):
    data: DocumentView


class DocumentPage(BaseModel):
    items: list[DocumentSummary]
    total: int
    page: int
    page_size: int


class DocumentsEnvelope(BaseModel):
    data: DocumentPage


class RevisionView(BaseModel):
    version: int
    title: str
    kind: Literal["txt", "md"]
    status: Literal["active", "inactive"]
    fingerprint: str
    author_id: str
    created_at: datetime


class RevisionPage(BaseModel):
    items: list[RevisionView]
    total: int
    page: int
    page_size: int


class RevisionsEnvelope(BaseModel):
    data: RevisionPage


class SourceView(BaseModel):
    source_id: str
    version: int
    title: str
    locator: str
    text: str
    kind: Literal["knowledge"]
    fingerprint: str
    owner_id: str


class SearchEnvelope(BaseModel):
    data: list[SourceView]


class DeletedView(BaseModel):
    id: str
    version: int
    status: Literal["deleted"]


class DeletedEnvelope(BaseModel):
    data: DeletedView
