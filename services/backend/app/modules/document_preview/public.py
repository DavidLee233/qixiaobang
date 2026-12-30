"""确认入库组合根：只通过知识/文件公开门面装配同一请求事务，无启动副作用。"""

from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.commerce.public import UploadedDocuments
from app.modules.knowledge.public import KnowledgeAccess
from .importing import DocumentImports
from .infrastructure import ImportRepository


def service(session: Session, actor: Principal) -> DocumentImports:
    """本地写入不调用检索或联网；复用原知识权限与同意守卫。"""
    return DocumentImports(
        KnowledgeAccess(session, actor).service,
        UploadedDocuments(session, actor),
        ImportRepository(session, actor),
    )


def expire_drafts(session: Session, actor: Principal) -> None:
    """独立于客户端是否再次访问，维护任务定期擦除过期或停用主体的未确认内容。"""
    from datetime import UTC, datetime
    from app.identity import processing_identity_active
    from .ocr_repository import JobRepository

    JobRepository(session, actor).expire(
        datetime.now(UTC), revoked=not processing_identity_active(session, actor)
    )
