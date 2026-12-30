"""老板驾驶舱的待决、逾期和待复盘三栏，只在请求事务内组合各业务域的查询端口。

总览三栏合用一条只读语句，单栏翻页只读该栏；计数、授权与分页共用语句快照。既不标记已读，也不代替原页面
执行任何处理。数据库异常交由请求事务处理，不把失败伪装成零待办。
"""

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Date, and_, case, func, literal, or_, select, true, union_all
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement, Select
from sqlalchemy.sql.selectable import Exists

from app.core import Principal, fail
from app.identity import User
from app.modules.actions.dashboard_port import completed_dispatches, overdue_actions
from app.modules.matters.dashboard_port import pending_approvals, reviewable_decisions
from app.modules.reviews.dashboard_port import latest_reviews

SECTIONS = ("approvals", "overdue", "reviews")


def _active_admin(actor: Principal) -> Exists:
    """汇总和分页共用当前成员条件，平台运营名单不产生企业内查看权限。"""
    return (
        select(User.id)
        .where(
            User.id == actor.user_id,
            User.tenant_id == actor.tenant_id,
            User.active.is_(True),
            User.role == "admin",
        )
        .exists()
    )


def authorize(session: Session, actor: Principal) -> None:
    """请求进入和出站均取数据库当前值，绕过 ORM 对象缓存，不跨工作区锁持有用户行锁。"""
    if actor.role != "admin" or not session.scalar(select(_active_admin(actor))):
        fail(403, "仅本企业在职管理员可查看驾驶舱")


def _reviews(session: Session, actor: Principal) -> Select[Any]:
    """复盘以验收行动为入口。先匹配当前批准轮次，再区分无记录与最新待确认稿。

    终态与版本不匹配的复盘必须在左连接后排除，否则它们会因连接失败变成未开始。
    草稿用最后编辑时间排序，入口编号和版本始终属于行动，不能用复盘版本替代。
    """
    action = completed_dispatches(session, actor)
    decision = reviewable_decisions(actor)
    review = latest_reviews(actor)
    missing = review.c.action_id.is_(None)
    return (
        select(
            action.c.id,
            action.c.title,
            action.c.version,
            case((missing, "not_started"), else_="draft").label("status"),
            func.coalesce(review.c.updated_at, action.c.updated_at).label("updated_at"),
            action.c.due_date,
        )
        .join(
            decision,
            and_(action.c.matter_id == decision.c.id, action.c.matter_version == decision.c.version),
        )
        .outerjoin(review, action.c.id == review.c.action_id)
        .where(or_(missing, and_(review.c.status == "pending", review.c.action_version == action.c.version)))
    )


def _utc(value: datetime) -> str:
    # 合成 SQLite 回读不带时区，但写入时已按 UTC 记录；不能用宿主机时区补齐。
    return (value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _ordering(columns: Any) -> tuple[Any, ...]:
    # 只有逾期栏按到期日优先，复盘虽有截止日却按最后变更排序。编号打破时间并列。
    return (columns.sort_due, columns.updated_at.desc(), columns.id)


def _page_query(
    session: Session,
    actor: Principal,
    section: str,
    day: date,
    page: int,
    size: int,
    allowed: ColumnElement[bool],
) -> Select[Any]:
    """各栏先独立计数、排序和截页，避免合并后共用 LIMIT 使某一栏挤掉其他栏。"""
    source: Select[Any]
    if section == "approvals":
        source = select(pending_approvals(actor), literal(None, type_=Date).label("due_date"))
    elif section == "overdue":
        source = select(overdue_actions(session, actor, day))
    else:
        source = _reviews(session, actor)

    sort_due = source.selected_columns.due_date if section == "overdue" else literal(None, type_=Date)
    candidates = source.add_columns(sort_due.label("sort_due")).where(allowed).cte()
    stats = select(func.count().label("total")).select_from(candidates).subquery()
    selected = (
        select(candidates).order_by(*_ordering(candidates.c)).offset((page - 1) * size).limit(size).subquery()
    )
    # 左连接为无数据或越界的栏目保留一行统计，不在分支顶层排序，兼容 SQLite 的联合查询。
    return (
        select(literal(section).label("section"), stats, selected)
        .select_from(stats)
        .outerjoin(selected, true())
    )


def _pages(
    session: Session, actor: Principal, sections: tuple[str, ...], day: date, page: int, size: int
) -> dict[str, dict[str, Any]]:
    """登录与查询之间可能发生离职、调离或降权。即使全部为空，也必须区分失权和无事可办。"""
    if any(section not in SECTIONS for section in sections) or page < 1 or not 1 <= size <= 20:
        fail(422, "驾驶舱分类或分页参数无效")
    if actor.role != "admin":
        fail(403, "仅本企业在职管理员可查看驾驶舱")

    # 在本条语句内共用实时身份判断，不能复用请求进入时的鉴权结果。
    access = select(_active_admin(actor).label("allowed")).cte()
    allowed = select(access.c.allowed).scalar_subquery()
    parts = [_page_query(session, actor, name, day, page, size, allowed) for name in sections]
    combined = (parts[0] if len(parts) == 1 else union_all(*parts)).subquery()
    # UNION ALL 和左连接都不保证分支内部顺序；最外层只排序各栏已截取的少量行。
    stmt = select(allowed.label("allowed"), combined).order_by(combined.c.section, *_ordering(combined.c))
    rows = session.execute(stmt).mappings().all()
    if not rows[0]["allowed"]:
        fail(403, "当前驾驶舱权限已失效")

    result: dict[str, dict[str, Any]] = {
        name: {"items": [], "page": page, "page_size": size, "total": 0} for name in sections
    }
    for row in rows:
        section = row["section"]
        result[section]["total"] = row["total"]
        if row["id"] is None:  # 空页仍保留唯一的统计行，无需另发一次计数请求。
            continue
        due = row["due_date"]
        result[section]["items"].append(
            {
                "id": row["id"],
                "title": row["title"],
                "version": row["version"],
                "status": row["status"],
                "updated_at": _utc(row["updated_at"]),
                "due_date": due.isoformat() if due is not None else None,
                "overdue_days": (day - due).days if section == "overdue" else None,
                "period_end": None,
            }
        )
    return result


def operations(
    session: Session, actor: Principal, section: str, day: date, page: int, size: int
) -> dict[str, Any]:
    """单栏只生成当前分类的查询；过滤与天数计算共用入口确定的北京业务日。"""
    return _pages(session, actor, (section,), day, page, size)[section]


def overview_operations(
    session: Session, actor: Principal, day: date, size: int
) -> dict[str, dict[str, Any]]:
    """一次读取三栏首页。在 READ COMMITTED 下，并发验收只能整体出现在语句前或后，
    同一行动不会以验收前的逾期状态和验收后的待复盘状态同时出现。
    """
    return _pages(session, actor, SECTIONS, day, 1, size)
