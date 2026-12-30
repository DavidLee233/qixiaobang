"""知识库独立持久模型，只有主迁移/注册显式导入后才能部署使用。

公司 owner_id 固定为空串，author_id 记录真实创建/修订人；禁止以空作者替代
审计。复合外键约束后代的文档、版本、企业及 owner，防止跨作用域引用。
应用内无 create_all、启动建表、网络调用或提交。删除清理正文，仅保留文档墓碑。
"""

from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.core import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


class KnowledgeScope(Base):
    """公司知识库额外事务锁；个人锁先由 workspace 公开写守卫获取。

    同一公司的管理员共享 owner_id='' 锁；检索处理也可取同一锁来串行核对来源。
    不取其它成员的个人锁，避免两位管理员形成循环等待。
    """

    __tablename__ = "knowledge_scope"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_document"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "owner_id"),
        CheckConstraint("(scope = 'company' AND owner_id = '') OR (scope = 'private' AND owner_id <> '')"),
        CheckConstraint("status IN ('active', 'inactive', 'deleted') AND version > 0"),
        Index("ix_knowledge_document_scope", "tenant_id", "owner_id", "status", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    author_id: Mapped[str] = mapped_column(String(36))
    scope: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(8))
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class KnowledgeRevision(Base):
    """每次内容修订/停用均留不可变快照；显式删除会清除全部历史正文。"""

    __tablename__ = "knowledge_revision"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "tenant_id", "owner_id"],
            ["knowledge_document.id", "knowledge_document.tenant_id", "knowledge_document.owner_id"],
        ),
        UniqueConstraint("document_id", "version", "tenant_id", "owner_id"),
    )
    document_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    author_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    fingerprint: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunk"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "version", "tenant_id", "owner_id"],
            [
                "knowledge_revision.document_id",
                "knowledge_revision.version",
                "knowledge_revision.tenant_id",
                "knowledge_revision.owner_id",
            ],
        ),
        UniqueConstraint("document_id", "version", "ordinal"),
        CheckConstraint("length(text) <= 1200 AND ordinal > 0 AND ordinal <= 300"),
        Index("ix_knowledge_chunk_scope", "tenant_id", "owner_id", "status", "document_id", "version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    document_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int] = mapped_column(Integer)
    ordinal: Mapped[int] = mapped_column(Integer)
    locator: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text)
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
