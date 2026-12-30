"""共享版查询与条件写入。所有查询都限制企业；数据库行策略为附加防线，不代替用例鉴权。"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4
from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.sql import Select
from app.core import Principal
from app.identity import User
from .domain import require, today, LessonError, View
from .models import Publication as Row, Event, Department, UseMark


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor
        self.tenant, self.uid = actor.tenant_id, actor.user_id

    def lock(self, kind: str, key: str) -> None:
        """部门调动与本人复用共用成员锁；复用与撤销共用经验锁，不向读者授予 UPDATE。"""
        if self.session.get_bind().dialect.name == "postgresql":
            self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name,0))"),
                {"name": f"business-lesson:{self.tenant}:{kind}:{key}"},
            )

    def members(self) -> Select[tuple[str, str]]:
        return select(User.id, User.role).where(User.tenant_id == self.tenant, User.active.is_(True))

    def authorize(self, *, admin: bool = False, write: bool = False) -> None:
        """等待锁之后再读取当前角色。降权不沿用旧会话，升权也须经新请求确认。"""
        stmt = self.members().where(User.id == self.uid)
        if write:
            stmt = stmt.with_for_update(read=True)
        member = self.session.execute(stmt).first()
        require(
            member is not None and member.role == self.actor.role and (not admin or member.role == "admin"),
            403,
            "lesson_access",
            "成员权限已变化或无权管理，请刷新",
        )

    def directory(self) -> list[dict[str, Any]]:
        # 名册左侧是身份表。部门策略只能隐藏右侧的归属，不能隐藏左侧的成员编号。
        # 用同一语句的独立 EXISTS 守卫整个结果集，防止首次鉴权后管理员刚好被降权。
        allowed = self.members().where(User.id == self.uid, User.role == "admin").correlate(None).exists()
        stmt = (
            self.members()
            .where(allowed)
            .outerjoin(Department, and_(Department.tenant_id == self.tenant, Department.user_id == User.id))
            .add_columns(Department.department, Department.version)
            .order_by(User.id)
        )
        result = [
            dict(id=uid, department=dept or "", version=version or 0)
            for uid, _, dept, version in self.session.execute(stmt)
        ]
        # 合法名册至少包含管理员本人。空集意味着权限失效，不能当作空企业展示。
        require(
            bool(result) and self.actor.role == "admin", 403, "lesson_access", "部门管理权限已失效，请刷新"
        )
        return result

    def assign(self, uid: str, name: str, version: int) -> None:
        self.lock("member", uid)
        self.authorize(admin=True, write=True)
        member = self.session.scalar(self.members().where(User.id == uid).with_for_update(read=True))
        require(member is not None, 404, "member_missing", "请选择本企业在职成员")
        row = self.session.get(Department, (self.tenant, uid), populate_existing=True)
        require((row.version if row else 0) == version, 409, "department_changed", "部门分配已变化，请刷新")
        if row is None:
            row = Department(tenant_id=self.tenant, user_id=uid)
        row.assigned_by = self.uid
        row.department = name
        row.updated_at = datetime.now(UTC)
        self.persist(row)

    def department_exists(self, name: str) -> bool:
        if not name:
            return True
        stmt = self.members().join(
            Department, and_(Department.tenant_id == self.tenant, Department.user_id == User.id)
        )
        return self.session.scalar(stmt.where(Department.department == name).limit(1)) is not None

    def scope(self) -> Any:
        # 直接在查询中判断成员归属，禁止先分页再过滤，否则总量与空页均会泄密。
        return or_(
            Row.department == "",
            select(Department.user_id)
            .where(
                Department.tenant_id == self.tenant,
                Department.user_id == self.uid,
                Department.department == Row.department,
            )
            .exists(),
        )

    def visible(self, view: View | None = None) -> Select[tuple[Row]]:
        member = self.members().where(User.id == self.uid, User.role == self.actor.role).exists()
        stmt = select(Row).where(Row.tenant_id == self.tenant, member)
        public = and_(Row.status == "published", Row.valid_until >= today(), self.scope())
        if view == "library":
            return stmt.where(public)
        if view == "mine":
            return stmt.where(Row.owner_id == self.uid)
        if self.actor.role == "admin":
            return stmt
        return stmt.where(or_(Row.owner_id == self.uid, public))

    def page(self, view: View, page: int, size: int, q: str) -> tuple[list[Row], int]:
        stmt = self.visible(view)
        if q:
            stmt = stmt.where(
                or_(
                    *(field.contains(q, autoescape=True) for field in (Row.title, Row.lesson, Row.conditions))
                )
            )
        total = self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.session.scalars(
            stmt.order_by(Row.updated_at.desc(), Row.id).offset((page - 1) * size).limit(size)
        )
        return list(rows), total

    def get(self, identifier: str) -> Row:
        row = self.session.scalar(
            self.visible().where(Row.id == identifier).execution_options(populate_existing=True)
        )
        if row is None:
            raise LessonError(404, "lesson_missing", "经验不存在或当前无权查看")
        return row

    def in_scope(self, identifier: str) -> bool:
        return self.session.scalar(self.visible("library").where(Row.id == identifier)) is not None

    def replay(self, key: str, digest: str) -> str | None:
        prior = self.session.execute(
            select(Event.lesson_id, Event.digest).where(
                Event.tenant_id == self.tenant, Event.actor_id == self.uid, Event.request_key == key
            )
        ).first()
        if not prior:
            return None
        require(prior.digest == digest, 409, "lesson_key_conflict", "请求编号已用于其他操作")
        return str(prior.lesson_id)

    def related(self, rows: list[Row]) -> tuple[dict[str, int], set[str], dict[tuple[str, int], str]]:
        """每页固定次数取计数、本人复用状态和审核意见，不返回旁人的复用用途。"""
        ids = [r.id for r in rows]
        if not ids:
            return {}, set(), {}
        counts = {
            k: int(n)
            for k, n in self.session.execute(
                select(UseMark.lesson_id, func.count())
                .where(UseMark.tenant_id == self.tenant, UseMark.lesson_id.in_(ids))
                .group_by(UseMark.lesson_id)
            )
        }
        own = set(
            self.session.scalars(
                select(Event.lesson_id).where(
                    Event.tenant_id == self.tenant, Event.actor_id == self.uid, Event.used_lesson.in_(ids)
                )
            )
        )
        allowed = [r.id for r in rows if r.owner_id == self.uid or self.actor.role == "admin"]
        notes = {
            (k, v): n
            for k, v, n in self.session.execute(
                select(Event.lesson_id, Event.version, Event.note).where(
                    Event.tenant_id == self.tenant,
                    Event.lesson_id.in_(allowed),
                    Event.operation.in_(["approve", "reject", "revoke"]),
                )
            )
        }
        return counts, own, notes

    def persist(self, row: Row | Department | Event | UseMark) -> None:
        """版本列比较和唯一约束兜底。异常沿请求事务传播，回滚整次写入及统计。"""
        try:
            self.session.add(row)
            self.session.flush()
        except StaleDataError as exc:
            raise LessonError(409, "lesson_changed", "记录已被其他人更新，请刷新") from exc
        except IntegrityError as exc:
            name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            sqlite = self.session.get_bind().dialect.name == "sqlite" and str(exc.orig).startswith(
                "UNIQUE constraint failed:"
            )
            if sqlite or name in {
                "uq_lesson_active",
                "uq_lesson_request",
                "uq_lesson_once",
                "lesson_department_pkey",
            }:
                raise LessonError(
                    409, "lesson_duplicate", "已有该范围的申请、复用或更新，请刷新核对"
                ) from exc
            raise

    def record(self, row: Row, operation: str, note: str, key: str, digest: str) -> None:
        """复用与审批分开记账，复用事件不覆盖审核意见或修改发布顺序。"""
        identifier = str(uuid4())
        self.persist(
            Event(
                id=identifier,
                tenant_id=self.tenant,
                actor_id=self.uid,
                lesson_id=row.id,
                used_lesson=row.id if operation == "reuse" else None,
                version=row.version,
                operation=operation,
                note=note,
                request_key=key,
                digest=digest,
                at=datetime.now(UTC),
            )
        )
        if operation == "reuse":
            self.persist(UseMark(id=identifier, tenant_id=self.tenant, lesson_id=row.id))

    def clear(self) -> int:
        """仅注销事务使用。清理本人申请和私人用途，其他人提交的共享版不因审核员注销而被删除。"""
        ids = select(Row.id).where(Row.tenant_id == self.tenant, Row.owner_id == self.uid)
        if self.session.get_bind().dialect.name == "sqlite":
            # 合成库可能关闭外键，不依赖其级联删除。
            events = select(Event.id).where(
                Event.tenant_id == self.tenant, or_(Event.actor_id == self.uid, Event.lesson_id.in_(ids))
            )
            self.session.execute(
                delete(UseMark).where(UseMark.id.in_(events)),
                execution_options={"synchronize_session": False},
            )
            self.session.execute(
                delete(Event).where(Event.tenant_id == self.tenant, Event.lesson_id.in_(ids)),
                execution_options={"synchronize_session": False},
            )
        self.session.execute(delete(Event).where(Event.tenant_id == self.tenant, Event.actor_id == self.uid))
        self.session.execute(
            delete(Department).where(Department.tenant_id == self.tenant, Department.user_id == self.uid)
        )
        return len(
            self.session.execute(
                delete(Row).where(Row.tenant_id == self.tenant, Row.owner_id == self.uid).returning(Row.id)
            ).all()
        )
