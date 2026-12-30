"""SQLAlchemy 适配器：封装所有 ORM/SQL，返回普通映射给应用层。

不 commit；HTTP 的 core.db 和维护命令的外部事务拥有提交权。异常直接抛出以便
整请求回滚，尤其不能在身份撤销失败后留下已撤回的半份状态。
"""

from copy import deepcopy
from collections.abc import Iterator
import hashlib
import importlib
from typing import Any, cast

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session

from . import models as m
from .domain import now, require

TABLES: dict[str, Any] = {
    c.__name__: c
    for c in (
        m.Profile,
        m.CompanyDraft,
        m.CompanyProfile,
        m.Conversation,
        m.Message,
        m.Memory,
        m.Task,
        m.Share,
        m.WatchSettings,
        m.WatchTopic,
        m.Notification,
        m.Consent,
        m.Feedback,
        m.Diagnostic,
        m.DeletionRequest,
        m.Revision,
    )
}


_MAINTENANCE_LOCK = "workspace_maintenance_owner_lock"


def processing_epoch(session: Session) -> object:
    """只用于使本 Session 的旧读取失效。标记不是同意凭证，不含主体或正文。"""
    return session.info.get("workspace_processing_epoch")


def lock_existing_company(session: Session, tenant_id: str, *, shared: bool = False) -> bool:
    """在本人锁之后、知识与账本锁之前锁定已存在的企业作用域，不创建行。

    发布方仍独占企业行。仅在本事务后续不会写企业资料的读取链使用 FOR SHARE，
    让不同成员并行核对资料，同时阻止发布、撤回或删除跨过本次读取。不能改为
    KEY SHARE，也不能让同一读取链中的嵌套验源再请求排他锁，避免双读者互等。
    缺行返回 False，不能推断持有锁或获得发布权限；数据库异常由调用方回滚。
    """
    return (
        session.scalar(
            select(m.Scope)
            .where(m.Scope.tenant_id == tenant_id, m.Scope.owner_id == "")
            .with_for_update(read=shared)
            .execution_options(populate_existing=True)
        )
        is not None
    )


class Repository:
    """权属约束是适配器默认行为，公共分享仅提供不可枚举令牌的专用读取。"""

    def __init__(self, session: Session, tenant_id: str, owner_id: str):
        self.session, self.tenant_id, self.owner_id = session, tenant_id, owner_id

    def _expire_processing(self, table: str) -> None:
        # 本人锁不阻止同一事务经另一仓储实例撤回、重新同意或申请注销。
        # 仅在写入授权表时替换哨兵。保存点回滚后也要求重新取证，避免复活
        # 撤回前的迭代器；不积累每个读取对象的引用。
        if table in ("Consent", "DeletionRequest"):
            self.session.info["workspace_processing_epoch"] = object()

    def lock(self) -> None:
        dialect = self.session.get_bind().dialect.name
        insert_scope: Any
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            insert_scope = pg_insert
        elif dialect == "sqlite":
            # 仅便于本地契约测试；SQLite 不代表生产行锁及 RLS 验收。
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            insert_scope = sqlite_insert
        else:
            raise RuntimeError("workspace requires PostgreSQL")
        self.session.execute(
            insert_scope(m.Scope)
            .values(tenant_id=self.tenant_id, owner_id=self.owner_id)
            .on_conflict_do_nothing()
        )
        self.session.execute(
            select(m.Scope)
            .where(m.Scope.tenant_id == self.tenant_id, m.Scope.owner_id == self.owner_id)
            .with_for_update()
        ).scalar_one()

    def lock_for_maintenance(self) -> bool:
        """取得本人排他锁，返回本次是否遇到了已占用的作用域行。

        只探测当前企业和本人的唯一父行，不跳过任何待维护向量。首次立即
        取得即持有到本事务结束。查空可能是行被占用或尚未创建，必须再按
        原顺序阻塞取锁；仍缺行才走幂等创建。两次查询之间恰好建行时最多
        保守缩小一批。等待后的授权必须由调用方另发新语句重新读取。
        """
        self.session.info.pop(_MAINTENANCE_LOCK, None)
        if self.session.get_bind().dialect.name == "postgresql":
            owner = select(m.Scope.tenant_id).where(
                m.Scope.tenant_id == self.tenant_id, m.Scope.owner_id == self.owner_id
            )
            contended = self.session.scalar(owner.with_for_update(skip_locked=True)) is None
            if not contended or self.session.scalar(owner.with_for_update()) is not None:
                # 仅把当前已锁定行交给紧随的授权检查，不记同意状态或权限。
                # 保存点回滚会释放子事务取得的锁，因此嵌套事务不交接。
                txn = self.session.get_transaction()
                if txn is not None and txn.is_active and not self.session.in_nested_transaction():
                    self.session.info[_MAINTENANCE_LOCK] = (txn, self.tenant_id, self.owner_id)
                return contended
        # SQLite 没有上述行锁语义，沿用原写入路径，不伪造争用反馈。
        self.lock()
        return False

    def lock_processing_state(self) -> tuple[m.Consent | None, str | None]:
        """先独占本人作用域，再用一条新语句读取同意代次和注销记录。

        PG 的已建作用域直接加锁，首次访问仍走原有并发安全的插入和重锁。
        不把授权联查塞进等待行锁的语句：等待期间另一事务可能刚撤回同意，
        需要锁后在 READ COMMITTED 下获取新快照。SQLite 沿用首次写入路径。
        """
        scope = m.Scope
        owner = (scope.tenant_id == self.tenant_id, scope.owner_id == self.owner_id)
        # 每次最多消费一次，只能省掉同一外层事务、同一行的重复 FOR UPDATE。
        # 会话跨提交或回滚复用、换主体、进入保存点均须走正常取锁路径。
        # 下面的授权联查始终用锁后新语句，不能凭持锁标记认定仍有权限。
        held = self.session.info.pop(_MAINTENANCE_LOCK, None)
        txn = self.session.get_transaction()
        handed_off = (
            txn is not None
            and txn.is_active
            and not self.session.in_nested_transaction()
            and held == (txn, self.tenant_id, self.owner_id)
        )
        if not handed_off and (
            self.session.get_bind().dialect.name != "postgresql"
            or self.session.scalar(select(scope.tenant_id).where(*owner).with_for_update()) is None
        ):
            self.lock()
        # 两表均有双权属唯一约束。无同意记录也必须看到注销申请。显式刷新
        # 避免长期 Session 命中旧同意对象；作用域消失或多行均抛错回滚。
        self.session.flush()
        statement = select(m.Consent, m.DeletionRequest.id).select_from(scope).where(*owner)
        for model in (m.Consent, m.DeletionRequest):
            statement = statement.outerjoin(
                model, and_(model.tenant_id == scope.tenant_id, model.owner_id == scope.owner_id)
            )
        consent, deletion = self.session.execute(statement.execution_options(populate_existing=True)).one()
        return consent, deletion

    @staticmethod
    def view(row: Any) -> dict[str, Any]:
        return {column.name: deepcopy(getattr(row, column.name)) for column in row.__table__.columns}

    def rows(self, table: str, **filters: Any) -> list[dict[str, Any]]:
        model = TABLES[table]
        statement = select(model).where(model.tenant_id == self.tenant_id, model.owner_id == self.owner_id)
        for key, value in filters.items():
            statement = statement.where(getattr(model, key) == value)
        return [
            self.view(row) for row in self.session.scalars(statement.order_by(model.created_at, model.id))
        ]

    def get(self, table: str, resource_id: str) -> dict[str, Any]:
        rows = self.rows(table, id=resource_id)
        require(bool(rows), 404, "not_found", "资源不存在或不可访问")
        return rows[0]

    def meeting_memory_ids(self, meeting_id: str) -> Iterator[tuple[str, ...]]:
        """本人会议的全部状态记忆ID，每批256项；不加载正文或其它模块表。

        调用用例已持本人scope并核对会议权属/CAS。不限24条召回窗口，避免
        窗口外旧向量遗漏；只返回普通ID，查询异常交外部事务整体回滚。
        """
        self.session.flush()
        identifiers = self.session.scalars(
            select(m.Memory.id).where(
                m.Memory.tenant_id == self.tenant_id,
                m.Memory.owner_id == self.owner_id,
                m.Memory.data["source"]["kind"].as_string() == "meeting",
                m.Memory.data["source"]["id"].as_string() == meeting_id,
            )
        )
        for batch in identifiers.partitions(256):
            yield tuple(batch)

    def recent_chat_messages(self, conversation_id: str, message_id: str) -> list[dict[str, Any]]:
        """公开ChatAccess专用有界查询；双权属/来源状态过滤在SQL中先执行。

        最多返回截至本问题的16条活动消息，不全量拉取长对话后在内存过滤，
        不读取后来追加的内容。业务层仍检查源消息是列表末条及字节预算。
        """
        scope = (
            m.Message.tenant_id == self.tenant_id,
            m.Message.owner_id == self.owner_id,
            m.Message.conversation_id == conversation_id,
            m.Message.status == "active",
        )
        source = self.session.scalar(select(m.Message).where(*scope, m.Message.id == message_id))
        require(source is not None, 404, "not_found", "问题不存在或已删除")
        assert source is not None
        rows = self.session.scalars(
            select(m.Message)
            .where(
                *scope,
                or_(
                    m.Message.created_at < source.created_at,
                    and_(m.Message.created_at == source.created_at, m.Message.id <= source.id),
                ),
            )
            .order_by(m.Message.created_at.desc(), m.Message.id.desc())
            .limit(16)
        )
        return list(reversed([self.view(row) for row in rows]))

    def add(self, table: str, data: dict[str, Any], status: str = "active", **fields: Any) -> dict[str, Any]:
        row = TABLES[table](
            tenant_id=self.tenant_id, owner_id=self.owner_id, data=deepcopy(data), status=status, **fields
        )
        self.session.add(row)
        self.session.flush()
        self._expire_processing(table)
        return self.view(row)

    def change(
        self, table: str, resource_id: str, version: int, data: dict[str, Any], status: str | None = None
    ) -> dict[str, Any]:
        model = TABLES[table]
        row = self.session.scalar(
            select(model)
            .where(
                model.id == resource_id, model.tenant_id == self.tenant_id, model.owner_id == self.owner_id
            )
            .with_for_update()
        )
        require(row is not None, 404, "not_found", "资源不存在或不可访问")
        assert row is not None
        require(row.version == version, 409, "version_conflict", "资料已更新，请刷新后重试")
        row.data, row.version, row.updated_at = deepcopy(data), version + 1, now()
        if status is not None:
            row.status = status
        self.session.flush()
        self._expire_processing(table)
        if table in {"Memory", "Message", "Conversation", "Consent", "DeletionRequest"}:
            from app.modules.semantic_memory.public import invalidate
            from app.core import Principal

            invalidate(
                self.session,
                Principal(self.owner_id, self.tenant_id, "member"),
                resource_id if table == "Memory" else None,
            )
        return self.view(row)

    def revision(self, kind: str, row: dict[str, Any]) -> None:
        self.add(
            "Revision",
            {"snapshot": row["data"], "resource_status": row["status"]},
            resource_type=kind,
            resource_id=row["id"],
            version=row["version"],
        )

    def report_archive(self, task_id: str, version: int) -> dict[str, Any] | None:
        """历史报告专用双权属查询；不把通用审计快照开放给归档接口。"""
        row = self.session.scalar(
            select(m.Revision).where(
                m.Revision.tenant_id == self.tenant_id,
                m.Revision.owner_id == self.owner_id,
                m.Revision.resource_type == "ReportArchive",
                m.Revision.resource_id == task_id,
                m.Revision.version == version,
            )
        )
        return self.view(row) if row is not None else None

    def report_archives(
        self, task_id: str | None, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        """分页在SQL执行；维护使用全部本人归档，HTTP必须先检查具体报告。

        版本号来自归档时宿主乐观锁而非连续序号，按版本倒序且ID兜底稳定分页。
        不读其它审计种类/企业共享资料；调用方持本人scope锁保证计数/页一致。
        """
        scope = [
            m.Revision.tenant_id == self.tenant_id,
            m.Revision.owner_id == self.owner_id,
            m.Revision.resource_type == "ReportArchive",
        ]
        if task_id is not None:
            scope.append(m.Revision.resource_id == task_id)
        total = self.session.scalar(select(func.count()).select_from(m.Revision).where(*scope)) or 0
        rows = self.session.scalars(
            select(m.Revision)
            .where(*scope)
            .order_by(m.Revision.version.desc(), m.Revision.id)
            .offset(offset)
            .limit(limit)
        )
        return [self.view(row) for row in rows], total

    def redact_report_archive(self, identifier: str) -> None:
        """清理是不可变归档的唯一修改例外；保留原版本墓碑而不占用下一版本。

        只清明确失效的本人归档。调用者已锁、已确认来源失效或同意撤回；
        不追加含旧正文的审计副本，失败由外部事务回滚，不改变账务事实。
        """
        row = self.session.scalar(
            select(m.Revision)
            .where(
                m.Revision.id == identifier,
                m.Revision.tenant_id == self.tenant_id,
                m.Revision.owner_id == self.owner_id,
                m.Revision.resource_type == "ReportArchive",
            )
            .with_for_update()
        )
        require(row is not None, 404, "not_found", "归档不存在")
        assert row is not None
        row.data, row.status, row.updated_at = {}, "source_deleted", now()
        self.session.flush()

    def redact(self, table: str) -> int:
        """注销专用最小化：清空正文和历史快照，仅留权属、ID、状态和时间。

        正常业务不得修改Revision，个人删除清理是唯一例外，不能另写带正文的
        新审计副本。调用者须先锁并确认已有经身份验证的注销请求。
        """
        model = TABLES[table]
        rows = list(
            self.session.scalars(
                select(model)
                .where(model.tenant_id == self.tenant_id, model.owner_id == self.owner_id)
                .with_for_update()
            )
        )
        for row in rows:
            row.data = {}
            row.status = "deleted"
            row.updated_at = now()
        self.session.flush()
        if rows:
            self._expire_processing(table)
        return len(rows)

    def public_share(self, token: str) -> dict[str, Any] | None:
        row = self.session.scalar(
            select(m.Share).where(m.Share.token_hash == hashlib.sha256(token.encode()).hexdigest())
        )
        return self.view(row) if row is not None else None


def public_read(session: Session, token: str) -> dict[str, Any] | None:
    """匿名入口唯一数据库能力；受限函数执行跨RLS源验证，不能退回全表读取。

    使用绑定参数且事务局部设置，连接池不继承分享能力。函数缺失即明确受限，
    不捕获 SQL 异常后在已中止的 PG 事务内继续工作。函数部署由主迁移负责。
    """
    from .domain import WorkspaceError

    if session.get_bind().dialect.name != "postgresql":
        raise WorkspaceError(501, "public_share_unconfigured", "公开分享受限数据库函数未配置")
    digest = hashlib.sha256(token.encode()).hexdigest()
    session.execute(text("SELECT set_config('qxb.share', :digest, true)"), {"digest": digest})
    installed = session.scalar(text("SELECT to_regprocedure('qxb_public_share(text)') IS NOT NULL"))
    if not installed:
        raise WorkspaceError(501, "public_share_unconfigured", "公开分享受限数据库函数未配置")
    return cast(
        dict[str, Any] | None, session.scalar(text("SELECT qxb_public_share(:digest)"), {"digest": digest})
    )


class IdentityAdapter:
    """仅调用 identity 公开函数，不读取其 ORM，也不改变认证用户名。

    缺少安全确认/会话撤销能力时失败关闭；公开函数应参与同一请求事务且不commit。
    """

    def __init__(self, session: Session, user_id: str):
        self.session, self.user_id = session, user_id

    def withdraw(self) -> None:
        from .domain import require

        identity = importlib.import_module("app.identity")
        revoke = getattr(identity, "revoke_user_sessions", None)
        require(callable(revoke), 501, "identity_revoke_unconfigured", "身份模块尚未接通同意撤回的会话撤销")
        assert callable(revoke)
        revoke(self.session, self.user_id)

    def delete(self, confirmation_password: str) -> None:
        from .domain import require

        identity = importlib.import_module("app.identity")
        delete = getattr(identity, "delete_account", None)
        require(
            callable(delete),
            501,
            "identity_confirmation_unconfigured",
            "身份模块尚未接通注销确认与企业管理员校验",
        )
        assert callable(delete)
        delete(self.session, self.user_id, confirmation_password)


def validate_avatar(session: Session, actor: Any, file_id: str) -> None:
    """文件归属、提交状态和图片类型交给commerce公开用例，不跨模块读取私表。"""
    from .domain import require

    commerce = importlib.import_module("app.modules.commerce.application")
    validate = getattr(commerce, "validate_avatar", None)
    require(callable(validate), 501, "avatar_authorization_unconfigured", "头像文件授权接口尚未接通")
    assert callable(validate)
    try:
        validate(session, actor, file_id)
    except commerce.CommerceError as error:
        from .domain import WorkspaceError

        raise WorkspaceError(error.status, error.code, "头像文件不存在、不可访问或尚未确认") from error
