"""SQLAlchemy 仓储与授权适配：所有查询先限定企业及 private/company 所有权。

不会 SELECT 全库后交给 Python 排名。向量候选也先在 SQL 授权并限量，
不以关键词命中作为向量候选前提。公司 owner_id=''，私有仅本人；SQL 同时
核对文档、修订、块的复合权属和当前版本。SQLite 仅是功能测试适配，真实锁与
RLS 须由主迁移在 PostgreSQL 验证。所有操作只 flush，提交/回滚由请求事务负责。
"""

from typing import Any
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.workspace.public import require_processing_allowed
from .domain import Block, fingerprint, require
from .models import (
    KnowledgeChunk as Chunk,
    KnowledgeDocument as Document,
    KnowledgeRevision as Revision,
    KnowledgeScope,
    now,
)

Row = dict[str, Any]


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def guard(self, company: bool) -> None:
        """固定锁顺序：workspace 本人锁/同意检查 → 公司知识库锁 → 文档行锁。

        公司检索也使用公司锁，保证同事务 validate_refs 与管理员修订/删除串行。
        该锁覆盖知识写入。文件确认入口先取本锁再取商务账户；0027源删除
        触发器仅锁关联文档，不倒取公司锁，因此不会与此顺序构成锁环。
        通用手工材料仍不接受文件ID/URL；来源绑定由独立确认用例拥有。
        """
        require_processing_allowed(self.session, self.actor)
        if not company:
            return
        dialect = self.session.get_bind().dialect.name
        insert_scope: Any
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            insert_scope = pg_insert
        elif dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            insert_scope = sqlite_insert
        else:
            raise RuntimeError("knowledge requires PostgreSQL")
        self.session.execute(
            insert_scope(KnowledgeScope)
            .values(tenant_id=self.actor.tenant_id, owner_id="")
            .on_conflict_do_nothing()
        )
        self.session.execute(
            select(KnowledgeScope)
            .where(KnowledgeScope.tenant_id == self.actor.tenant_id, KnowledgeScope.owner_id == "")
            .with_for_update()
        ).scalar_one()

    def scope(self, model: Any) -> Any:
        return and_(
            model.tenant_id == self.actor.tenant_id,
            or_(
                and_(model.scope == "private", model.owner_id == self.actor.user_id),
                and_(model.scope == "company", model.owner_id == ""),
            ),
        )

    def owned_children(self, model: Any, document: Document) -> Any:
        return and_(
            model.document_id == document.id,
            model.tenant_id == self.actor.tenant_id,
            model.owner_id == document.owner_id,
        )

    def document(self, document_id: str, locked: bool = False) -> Document:
        statement = select(Document).where(
            self.scope(Document), Document.id == document_id, Document.status != "deleted"
        )
        if locked:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        document = self.session.scalar(statement)
        require(document is not None, 404, "knowledge_not_found", "材料不存在或不可访问")
        assert document is not None
        return document

    @staticmethod
    def summary(document: Document) -> Row:
        return {column.name: getattr(document, column.name) for column in document.__table__.columns}

    def get(self, document_id: str, *, locked: bool = False) -> Row:
        document = self.document(document_id, locked)
        content = self.session.scalar(
            select(Revision.content).where(
                self.owned_children(Revision, document), Revision.version == document.version
            )
        )
        require(content is not None, 409, "knowledge_revision_missing", "材料版本记录异常，请联系管理员")
        return {**self.summary(document), "content": content}

    def page(self, scope: str | None, page: int, page_size: int) -> Row:
        filters = [self.scope(Document), Document.status != "deleted"]
        if scope is not None:
            filters.append(Document.scope == scope)
        total = self.session.scalar(select(func.count()).select_from(Document).where(*filters)) or 0
        rows = self.session.scalars(
            select(Document)
            .where(*filters)
            .order_by(Document.created_at.desc(), Document.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return {
            "items": [self.summary(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def revisions(self, document_id: str, page: int, page_size: int) -> Row:
        document = self.document(document_id)
        filters = self.owned_children(Revision, document)
        total = self.session.scalar(select(func.count()).select_from(Revision).where(filters)) or 0
        rows = self.session.scalars(
            select(Revision)
            .where(filters)
            .order_by(Revision.version.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        # 历史列表只返回元数据，避免列表无界搬运每版最多 200 KiB 正文。
        fields = ("version", "title", "kind", "status", "fingerprint", "author_id", "created_at")
        return {
            "items": [{key: getattr(row, key) for key in fields} for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def snapshot(self, document: Document, content: str, blocks: list[Block]) -> None:
        """父版本先 flush 再追加块；不依赖隐式 ORM 关系推断复合外键顺序。"""
        self.session.add(
            Revision(
                document_id=document.id,
                tenant_id=document.tenant_id,
                owner_id=document.owner_id,
                author_id=self.actor.user_id,
                version=document.version,
                title=document.title,
                kind=document.kind,
                status=document.status,
                content=content,
                fingerprint=document.fingerprint,
            )
        )
        self.session.flush()
        for block in blocks:
            self.session.add(
                Chunk(
                    document_id=document.id,
                    tenant_id=document.tenant_id,
                    owner_id=document.owner_id,
                    version=document.version,
                    ordinal=block.ordinal,
                    locator=block.locator,
                    text=block.text,
                    fingerprint=block.fingerprint,
                    status="active",
                )
            )
        self.session.flush()

    def add(self, title: str, content: str, kind: str, scope: str, blocks: list[Block]) -> Row:
        document = Document(
            tenant_id=self.actor.tenant_id,
            owner_id="" if scope == "company" else self.actor.user_id,
            author_id=self.actor.user_id,
            scope=scope,
            title=title,
            kind=kind,
            fingerprint=fingerprint(content),
            status="active",
            version=1,
        )
        self.session.add(document)
        self.session.flush()
        self.snapshot(document, content, blocks)
        return self.get(document.id)

    def revise(self, document_id: str, title: str, content: str, kind: str, blocks: list[Block]) -> Row:
        document = self.document(document_id)
        self.session.execute(
            update(Chunk).where(self.owned_children(Chunk, document)).values(status="superseded")
        )
        document.version += 1
        document.title, document.kind, document.fingerprint = title, kind, fingerprint(content)
        document.updated_at = now()
        self.session.flush()
        self.snapshot(document, content, blocks)
        return self.get(document_id)

    def deactivate(self, document_id: str) -> Row:
        document = self.document(document_id)
        old = self.get(document_id)
        document.version += 1
        document.status, document.updated_at = "inactive", now()
        self.session.execute(
            update(Chunk).where(self.owned_children(Chunk, document)).values(status="inactive")
        )
        self.session.flush()
        self.snapshot(document, old["content"], [])
        return self.get(document_id)

    def delete(self, document_id: str) -> Row:
        """先清块再清历史正文，最后写无正文墓碑；不留下旧版本可绕过删除召回。

        author/tenant/owner、版本和时间保留内部审计，标题/散列清空。没有外部
        文件/向量副本，故本事务就是本切片完整清理边界；失败由外层整体回滚。
        """
        document = self.document(document_id)
        self.session.execute(delete(Chunk).where(self.owned_children(Chunk, document)))
        self.session.execute(delete(Revision).where(self.owned_children(Revision, document)))
        document.version += 1
        document.status, document.updated_at = "deleted", now()
        document.title, document.fingerprint = "", ""
        self.session.flush()
        return {"id": document.id, "version": document.version, "status": "deleted"}

    def redact_private(self) -> int:
        """持有本人工作区锁；注销清理不走正常写守卫，不读取企业共享正文。"""
        documents = self.session.scalars(
            select(Document.id).where(
                Document.tenant_id == self.actor.tenant_id,
                Document.owner_id == self.actor.user_id,
                Document.scope == "private",
                Document.status != "deleted",
            )
        ).all()
        for document_id in documents:
            self.delete(document_id)
        return len(documents)

    def joined_chunks(self) -> Any:
        """SQL 权限是排名和读取正文的前置条件，并非先读取再 Python 过滤。

        仅 active 当前版本块；联接权属必须一致，不能靠单列 document_id 假定
        数据总是正确。主迁移仍须为所有四张表配置强制 RLS 与最小运行权限。
        """
        return (
            select(Chunk, Document)
            .join(
                Document,
                and_(
                    Chunk.document_id == Document.id,
                    Chunk.version == Document.version,
                    Chunk.tenant_id == Document.tenant_id,
                    Chunk.owner_id == Document.owner_id,
                ),
            )
            .where(
                self.scope(Document),
                Chunk.tenant_id == self.actor.tenant_id,
                Document.status == "active",
                Chunk.status == "active",
            )
        )

    def search(self, terms: list[str], limit: int) -> list[Row]:
        if not terms:
            return []
        score: Any = 0
        matches = []
        for term in terms:
            body_match = func.lower(Chunk.text).contains(term, autoescape=True)
            title_match = func.lower(Document.title).contains(term, autoescape=True)
            matches.extend([body_match, title_match])
            score = score + case((body_match, 1), else_=0) + case((title_match, 3), else_=0)
        rows = self.session.execute(
            self.joined_chunks()
            .where(or_(*matches))
            .order_by(score.desc(), Document.updated_at.desc(), Document.id, Chunk.ordinal)
            .limit(limit)
        )
        return [
            {
                "source_id": document.id,
                "version": document.version,
                "title": document.title,
                "locator": chunk.locator,
                "text": chunk.text,
                "kind": "knowledge",
                "fingerprint": chunk.fingerprint,
                "owner_id": document.owner_id,
            }
            for chunk, document in rows
        ]

    def candidates(self, limit: int) -> list[Row]:
        """读取有界、当前有效且已授权的候选，随后才允许向量化和重排。

        不用关键词预筛，保证注入的语义模型可以召回无字面重叠的候选。
        超过窗口时只取最近更新的块，稳定次序为文档 ID/块序号；这不是全量
        ANN 索引，不承诺窗口之外的召回率。正文不写入共享缓存或外部索引。
        调用方须先 guard，本方法不提交、不释放锁，亦不调用任何提供方。
        """
        rows = self.session.execute(
            self.joined_chunks().order_by(Document.updated_at.desc(), Document.id, Chunk.ordinal).limit(limit)
        )
        return [
            {
                "source_id": document.id,
                "version": document.version,
                "title": document.title,
                "locator": chunk.locator,
                "text": chunk.text,
                "kind": "knowledge",
                "fingerprint": chunk.fingerprint,
                "owner_id": document.owner_id,
            }
            for chunk, document in rows
        ]

    def valid_ref(self, ref: Row) -> bool:
        statement = self.joined_chunks().where(
            Document.id == ref["source_id"],
            Document.version == ref["version"],
            Document.owner_id == ref["owner_id"],
            Chunk.locator == ref["locator"],
            Chunk.fingerprint == ref["fingerprint"],
        )
        if "title" in ref:
            statement = statement.where(Document.title == ref["title"])
        return self.session.execute(statement.limit(1)).first() is not None
