"""已确认入库的来源账据，无未确认正文、凭据或存储路径。

owner 是实际上传/确认人；公司目标仍由知识库拥有，使用独立 target_owner_id
复合外键约束。每人每文件每范围仅一条记录，删除后保留绑定而不静默重建。
"""

from datetime import datetime
from typing import Any
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base
from app.modules.knowledge.models import now


class DocumentImport(Base):
    __tablename__ = "knowledge_document_import"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "tenant_id", "target_owner_id"],
            ["knowledge_document.id", "knowledge_document.tenant_id", "knowledge_document.owner_id"],
        ),
        ForeignKeyConstraint(
            ["file_id", "tenant_id", "owner_id"],
            ["commerce_file.id", "commerce_file.tenant_id", "commerce_file.owner_id"],
        ),
        UniqueConstraint("tenant_id", "owner_id", "file_id", "scope"),
        CheckConstraint(
            "(scope='private' AND target_owner_id=owner_id) OR (scope='company' AND target_owner_id='')"
        ),
        CheckConstraint(
            "source_version=1 AND length(preview_fingerprint)=64 AND length(request_fingerprint)=64"
        ),
    )
    document_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    target_owner_id: Mapped[str] = mapped_column(String(36))
    file_id: Mapped[str] = mapped_column(String(36))
    scope: Mapped[str] = mapped_column(String(16))
    source_version: Mapped[int] = mapped_column(Integer)
    parser_version: Mapped[str] = mapped_column(String(40))
    preview_fingerprint: Mapped[str] = mapped_column(String(64))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    # 仅记录原解析段落到知识正文字符区间的映射；不存另一份正文。
    locators: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class OcrJob(Base):
    """每个不可覆盖文件只保留一份临时草稿。重开更换 job_id，旧回执永不复用。

    blocks 仅存本人明确授权的中间结果，非知识、不可检索，最迟到期即拒读。
    个人作用域锁串行化创建与恢复；lease 令牌隔离超时、取消后的迟到结果。
    """

    __tablename__ = "document_ocr_job"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "tenant_id", "owner_id"],
            ["commerce_file.id", "commerce_file.tenant_id", "commerce_file.owner_id"],
        ),
        Index("ix_ocr_owner_queue", "tenant_id", "owner_id", "status", "updated_at"),
        CheckConstraint("status IN ('queued','running','failed','ready','cancelled','expired')"),
        CheckConstraint(
            "attempt BETWEEN 1 AND 3 AND completed_pages BETWEEN 0 AND total_pages AND total_pages <= 32"
        ),
        CheckConstraint("status <> 'ready' OR (total_pages > 0 AND completed_pages = total_pages)"),
        CheckConstraint(
            "(status='running' AND lease IS NOT NULL AND lease_until IS NOT NULL) OR "
            "(status<>'running' AND lease IS NULL AND lease_until IS NULL)"
        ),
    )
    file_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), unique=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    parser_version: Mapped[str] = mapped_column(String(40))
    source_digest: Mapped[str] = mapped_column(String(64))
    # 历史任务均为空，不能据部署变化推断用户同意。外部任务记录确认时的
    # 收件人和授权摘要，不存凭据、请求原图或允许名单。
    external_host: Mapped[str | None] = mapped_column(String(253))
    route_stamp: Mapped[str | None] = mapped_column(String(64))
    permission: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(String(40))
    attempt: Mapped[int] = mapped_column(Integer)
    completed_pages: Mapped[int] = mapped_column(Integer)
    total_pages: Mapped[int] = mapped_column(Integer)
    blocks: Mapped[list[dict[str, str]]] = mapped_column(JSON)
    checkpoint: Mapped[str] = mapped_column(String(64))
    lease: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
