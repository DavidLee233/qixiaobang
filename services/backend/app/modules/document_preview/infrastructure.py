"""来源账据仓储：SQL始终按认证主体限定，不跨模块读取知识或文件私表。

个人工作区锁由用例先取，随后公司知识锁和文件账户锁保证同文件确认串行；
唯一约束是数据库最后防线。这里只flush，不commit、重试或吞数据库错误。
"""

from typing import Any
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core import Principal
from .models import DocumentImport


class ImportRepository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def find(self, file_id: str, scope: str) -> dict[str, Any] | None:
        row = self.session.scalar(
            select(DocumentImport).where(
                DocumentImport.tenant_id == self.actor.tenant_id,
                DocumentImport.owner_id == self.actor.user_id,
                DocumentImport.file_id == file_id,
                DocumentImport.scope == scope,
            )
        )
        if row is None:
            return None
        return {"document_id": row.document_id, "request_fingerprint": row.request_fingerprint}

    def add(self, values: dict[str, Any]) -> None:
        self.session.add(
            DocumentImport(
                **values,
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
            )
        )
        self.session.flush()
