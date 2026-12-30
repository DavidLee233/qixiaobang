"""驾驶舱行动投影：沿用行动中心当前参与人规则，不加载验收凭证、历史或人员名册。"""

from datetime import date

from sqlalchemy import literal
from sqlalchemy.orm import Session
from sqlalchemy.sql import Subquery

from app.core import Principal
from .infrastructure import Repository
from .models import Action


def overdue_actions(session: Session, actor: Principal, day: date) -> Subquery:
    """原卡发生修订不影响履约；只按当前派发人或负责人查询，兼任也只返回一次。"""
    return (
        Repository(session, actor)
        .visible()
        .with_only_columns(
            Action.id, Action.title, Action.version, Action.status, Action.updated_at, Action.due_date
        )
        .where(Action.due_date < day, Action.status.not_in(("completed", "cancelled")))
        .subquery()
    )


def completed_dispatches(session: Session, actor: Principal) -> Subquery:
    """与 accepted_action 对齐。两个事项定位字段仅用于在 SQL 内验证批准轮次。"""
    return (
        Repository(session, actor)
        .visible()
        .with_only_columns(
            Action.id,
            Action.title,
            Action.version,
            Action.updated_at,
            Action.due_date,
            Action.matter_id,
            Action.matter_version,
        )
        .where(
            literal(actor.role == "admin"),
            Action.dispatcher_id == actor.user_id,
            Action.status == "completed",
        )
        .subquery()
    )
