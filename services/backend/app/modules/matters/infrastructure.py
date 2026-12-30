"""事项持久化：查询显式限租户/主体，PostgreSQL 策略做第二层限制。

写入沿用请求事务的本人 scope 锁，再锁事项行。只在提交时校验当次指定人，
执行决定时再次核验企业角色；读取不反向取得作者的资料锁。
"""

from typing import Any
from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select
from app.core import Principal
from app.identity import User
from .domain import MatterError
from .models import Link, Matter, Revision


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def administrators(self, identifier: str | None = None) -> list[str]:
        # 不查询用户名、已绑定号码或邮箱。提交事务保护选中的当前成员，
        # 避免离职或变更角色后仍按过期客户端列表发出新授权。
        stmt = select(User.id).where(
            User.tenant_id == self.actor.tenant_id, User.active.is_(True), User.role == "admin"
        )
        if identifier is not None:
            stmt = stmt.where(User.id == identifier).with_for_update(read=True)
        return list(self.session.scalars(stmt.order_by(User.id)))

    def visible(self) -> Select[tuple[Matter]]:
        a = self.actor
        scope = Matter.owner_id == a.user_id
        if a.role == "admin":
            scope = or_(scope, and_(Matter.approver_id == a.user_id, Matter.shared_from.is_not(None)))
        return select(Matter).where(Matter.tenant_id == a.tenant_id, scope)

    def page(self, page: int, size: int, kind: str | None, source: str | None) -> tuple[list[Matter], int]:
        stmt = self.visible()
        if source is not None:
            # 反向查询只匹配本人当前卡片，不能用猜测的来源 ID 试探审批收件箱。
            stmt = stmt.where(
                exists().where(
                    Link.matter_id == Matter.id,
                    Link.owner_id == self.actor.user_id,
                    Link.tenant_id == self.actor.tenant_id,
                    Link.card_version == Matter.card_version,
                    Link.kind == kind,
                    Link.source_id == source,
                )
            )
        total = self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        items = self.session.scalars(
            stmt.order_by(Matter.updated_at.desc(), Matter.id).offset((page - 1) * size).limit(size)
        )
        return list(items), total

    def lock_decision(self, identifier: str) -> None:
        """派发与修订共用事项级事务锁，不扩大批准人的 UPDATE 权限。

        PostgreSQL 下已批准的卡片只允许外部批准人 SELECT，不能靠 FOR UPDATE
        锁它。先串行化同一事项，再在新语句里读最新提交状态。事务结束自动释放。
        """
        if self.session.get_bind().dialect.name == "postgresql":
            self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                {"scope": f"business-matter:{self.actor.tenant_id}:{identifier}"},
            )

    def get(self, identifier: str, *, lock: bool = False) -> Matter:
        stmt = self.visible().where(Matter.id == identifier)
        if lock:
            self.lock_decision(identifier)
            stmt = stmt.with_for_update()
        row = self.session.scalar(stmt.execution_options(populate_existing=True))
        if row is None:
            raise MatterError(404, "matter_not_found", "事项不存在或已无权查看")
        return row

    def replay(self, key: str, digest: str) -> Matter | None:
        # 键的作用域是同一操作者。重放只返回当前仍有权限的最新详情，
        # 不重放旧响应体；旧审批人的权限撤销后无法借历史请求重读旧版。
        prior = self.session.scalar(
            select(Revision).where(
                Revision.tenant_id == self.actor.tenant_id,
                Revision.actor_id == self.actor.user_id,
                Revision.request_key == key,
            )
        )
        if prior is None:
            return None
        row = self.get(prior.matter_id)
        if prior.digest != digest:
            raise MatterError(409, "idempotency_conflict", "请求编号已用于其他内容，请刷新")
        return row

    def revisions(self, row: Matter) -> Select[tuple[Revision]]:
        stmt = select(Revision).where(
            Revision.matter_id == row.id,
            Revision.tenant_id == self.actor.tenant_id,
            Revision.owner_id == row.owner_id,
            Revision.version <= row.version,
        )
        if row.owner_id != self.actor.user_id:
            stmt = stmt.where(
                Revision.approver_id == self.actor.user_id,
                Revision.version >= (row.shared_from or row.version),
            )
        return stmt

    def snapshot(self, row: Matter, version: int) -> Revision:
        item = self.session.scalar(self.revisions(row).where(Revision.version == version))
        if item is None:
            raise MatterError(404, "version_not_found", "该版本不存在或不可查看")
        return item

    def history(self, row: Matter) -> list[dict[str, Any]]:
        # 历史列表不加载可能很大的方案正文。选择版本时另取完整卡片。
        stmt = self.revisions(row).with_only_columns(
            Revision.version,
            Revision.status,
            Revision.actor_id,
            Revision.at,
            Revision.reason,
            Revision.selected_option_id,
        )
        return [dict(r) for r in self.session.execute(stmt.order_by(Revision.version.desc())).mappings()]

    def links(self, row: Matter, version: int) -> list[dict[str, Any]]:
        if row.owner_id != self.actor.user_id:
            return []
        stmt = (
            select(Link)
            .where(
                Link.matter_id == row.id,
                Link.card_version == version,
                Link.owner_id == self.actor.user_id,
                Link.tenant_id == self.actor.tenant_id,
            )
            .order_by(Link.position)
        )
        return [
            {"kind": r.kind, "id": r.source_id, "version": r.source_version}
            for r in self.session.scalars(stmt)
        ]

    def record(self, row: Matter, revision: Revision, links: list[dict[str, Any]]) -> None:
        """先持久化主行以满足复合外键及新版本的 RLS，再同事务追加历史与资料引用。"""
        self.session.add(row)
        self.session.flush()
        self.session.add(revision)
        for position, source in enumerate(links):
            self.session.add(
                Link(
                    tenant_id=row.tenant_id,
                    owner_id=row.owner_id,
                    matter_id=row.id,
                    card_version=row.card_version,
                    kind=source["kind"],
                    source_id=source["id"],
                    source_version=source["version"],
                    position=position,
                )
            )
        try:
            self.session.flush()
        except IntegrityError as exc:
            # 重新提交给同一个人时，RLS 已隐藏上一轮的决定。复用旧的请求键
            # 在 replay 中查不到，唯一约束仍能识别。只转换此冲突，不泄露旧版
            # 内容；外层请求负责回滚主行更新，其他存储错误按原异常上报。
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == "uq_matter_request":
                raise MatterError(409, "idempotency_conflict", "请求编号已使用，请刷新后重新核对") from exc
            raise
