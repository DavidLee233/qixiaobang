"""行动中心持久化。所有 SQL 均限定企业和参与人，生产库另由强制 RLS 限制。"""

from datetime import date, timedelta
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.sql import Select

from app.core import Principal
from app.identity import User
from .domain import ActionError, Deadline, require
from .models import Action, ActionEvent, ActionProof


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def members(self, assignee: str | None = None) -> list[str]:
        """仅取本企业在职成员编号。正式派发同时锁定双方身份，防止停用或降权竞态。"""
        a = self.actor
        stmt = (
            select(User.id, User.role)
            .where(User.tenant_id == a.tenant_id, User.active.is_(True))
            .order_by(User.id)
        )
        if assignee is not None:
            stmt = stmt.where(User.id.in_([a.user_id, assignee])).with_for_update(read=True)
        roles = {uid: role for uid, role in self.session.execute(stmt)}
        require(
            roles.get(a.user_id) == "admin" and a.role == "admin", 403, "not_dispatcher", "当前派发权限已失效"
        )
        return list(roles)

    def visible(self) -> Select[tuple[Action]]:
        # 与决策权限彻底分离：其他管理员、事项原作者、资料所有人都不会自动获得执行记录。
        a = self.actor
        scope = Action.assignee_id == a.user_id
        if a.role == "admin":
            scope = or_(scope, Action.dispatcher_id == a.user_id)
        # 登录校验和实际读取可能是两条不同的数据库语句。若其间发生停用、
        # 调离企业或管理员降权，旧身份不能继续读凭证，原请求键也不例外。
        # 将资格作为不关联行动行的 EXISTS 条件，列表、计数、详情同一口径，
        # 不逐条查询成员。刷新身份后，普通成员仍可按负责人的身份读本人行动。
        member = select(User.id).where(
            User.id == a.user_id, User.tenant_id == a.tenant_id, User.active.is_(True)
        )
        if a.role == "admin":
            member = member.where(User.role == "admin")
        return select(Action).where(Action.tenant_id == a.tenant_id, scope, member.exists())

    def active_ids(self, rows: list[Action]) -> set[str]:
        """只取本页涉及的在职编号，不泄露离职原因或拉取全公司通讯录。"""
        return (
            set(
                self.session.scalars(
                    select(User.id).where(
                        User.tenant_id == self.actor.tenant_id,
                        User.active.is_(True),
                        User.id.in_({row.assignee_id for row in rows}),
                    )
                )
            )
            if rows
            else set()
        )

    def proofs(self, row: Action, version: int | None = None) -> dict[int, ActionProof]:
        """重新关联当前可读主行，旧负责人调离后不能凭历史版本下载或取得摘要。"""
        stmt = (
            select(ActionProof)
            .join(Action, Action.id == ActionProof.action_id)
            .where(
                ActionProof.tenant_id == self.actor.tenant_id,
                ActionProof.action_id == row.id,
                ActionProof.version <= row.version,
                Action.id.in_(self.visible().with_only_columns(Action.id)),
            )
        )
        if self.actor.user_id != row.dispatcher_id or self.actor.role != "admin":
            stmt = stmt.where(ActionProof.owner_id == self.actor.user_id)
        if version is not None:
            stmt = stmt.where(ActionProof.version == version)
        return {p.version: p for p in self.session.scalars(stmt)}

    def page(
        self,
        page: int,
        size: int,
        matter: str | None,
        status: str | None,
        day: date,
        deadline: Deadline | None,
    ) -> tuple[list[Action], int]:
        stmt = self.visible()
        if matter is not None:
            stmt = stmt.where(Action.matter_id == matter)
        if status is not None:
            stmt = stmt.where(Action.status == status)
        # 先按期限和终态过滤再计数与分页，列表和天数共用同一北京时间快照。
        if deadline:
            tomorrow = day + timedelta(days=1)
            window = {
                "attention": Action.due_date <= tomorrow,
                "today": Action.due_date == day,
                "overdue": Action.due_date < day,
                "upcoming": Action.due_date == tomorrow,
            }
            stmt = stmt.where(Action.status.not_in(("completed", "cancelled")), window[deadline]).order_by(
                Action.due_date
            )
        count = self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.session.scalars(
            stmt.order_by(Action.updated_at.desc(), Action.id).offset((page - 1) * size).limit(size)
        )
        return list(rows), count

    def get(self, identifier: str, *, lock: bool = False) -> Action:
        stmt = self.visible().where(Action.id == identifier)
        if lock:
            stmt = stmt.with_for_update()
        row = self.session.scalar(stmt.execution_options(populate_existing=True))
        if row is None:
            raise ActionError(404, "action_not_found", "行动不存在或无权访问")
        if lock:
            # 等待行锁期间可能发生停用或降权。重新读取并保护当前身份，防止
            # 请求进入时的管理员资格在离职之后仍然能够验收；新权限须刷新会话才使用。
            a = self.actor
            role = self.session.scalar(
                select(User.role)
                .where(User.tenant_id == a.tenant_id, User.id == a.user_id, User.active.is_(True))
                .with_for_update(read=True)
            )
            require(
                role is not None and (a.role != "admin" or role == "admin"),
                403,
                "action_access_changed",
                "当前权限已变化，请刷新后再试",
            )
        return row

    def replay(self, key: str, digest: str) -> Action | None:
        """同一请求只返回当前仍有权读取的详情。键不能覆盖旧操作或成为越权读取凭据。"""
        a = self.actor
        prior = self.session.execute(
            select(ActionEvent.action_id, ActionEvent.digest).where(
                ActionEvent.tenant_id == a.tenant_id,
                ActionEvent.actor_id == a.user_id,
                ActionEvent.request_key == key,
            )
        ).first()
        if prior is None:
            return None
        row = self.get(prior.action_id)
        require(prior.digest == digest, 409, "idempotency_conflict", "请求编号已用于其他操作，请刷新")
        return row

    def history(self, row: Action) -> list[ActionEvent]:
        # 必须先鉴权取主行，再限制历史上界，避免并发更新把新凭证拼接到旧详情。
        return list(
            self.session.scalars(
                select(ActionEvent)
                .where(
                    ActionEvent.tenant_id == self.actor.tenant_id,
                    ActionEvent.action_id == row.id,
                    ActionEvent.version <= row.version,
                )
                .order_by(ActionEvent.version.desc())
            )
        )

    def unique_dispatch(self, intent: str) -> None:
        # 在所属事项的事务锁内查重；SQLite 与 PostgreSQL 都有唯一约束兜底。
        prior = self.session.scalar(self.visible().where(Action.intent == intent))
        require(prior is None, 409, "duplicate_dispatch", "已派发相同的行动，请在行动中心查看")

    def record(self, row: Action, event: ActionEvent) -> None:
        """主表与历史由同一请求事务提交；先刷新当前版本，再由行策略核对历史。"""
        try:
            self.session.add(row)
            self.session.flush()
            self.session.add(event)
            self.session.flush()
        except StaleDataError as exc:
            raise ActionError(409, "version_conflict", "行动已更新，请刷新后重新核对") from exc
        except IntegrityError as exc:
            # 一般重试已由本人写锁与 replay 处理。仅识别已知唯一冲突，未知异常继续抛出。
            name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            # SQLite 不提供命名约束诊断，严格匹配这两组列，不把其他约束失败伪装为成功。
            sqlite_duplicate = self.session.get_bind().dialect.name == "sqlite" and str(exc.orig) in {
                "UNIQUE constraint failed: business_action.tenant_id, business_action.intent",
                "UNIQUE constraint failed: business_action_event.tenant_id, business_action_event.actor_id, business_action_event.request_key",
            }
            if name in {"uq_action_intent", "uq_action_request"} or sqlite_duplicate:
                raise ActionError(409, "action_conflict", "操作已提交，请刷新后核对") from exc
            raise
