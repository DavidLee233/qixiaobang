"""驾驶舱的事项查询端口。仅构造可组合的只读投影，不把卡片、理由和私有来源交给聚合层。"""

from sqlalchemy import and_, func, literal, or_, select
from sqlalchemy.sql import Subquery

from app.core import Principal
from .models import Matter, Revision


def pending_approvals(actor: Principal) -> Subquery:
    """与 can_decide 同口径：只认当前指定人，允许自审，作者身份本身不授予决策权。"""
    return (
        select(Matter.id, Matter.title, Matter.version, Matter.status, Matter.updated_at)
        .where(
            literal(actor.role == "admin"),
            Matter.tenant_id == actor.tenant_id,
            Matter.approver_id == actor.user_id,
            Matter.shared_from.is_not(None),
            Matter.status == "pending",
        )
        .subquery()
    )


def reviewable_decisions(actor: Principal) -> Subquery:
    """只投影本人当前批准、能提供复盘目标的事项和版本，与 review_target 保持一致。

    必须读取决定当版的快照，不能用草稿版本或只靠事项编号找旧批准记录。卡片最多
    五个方案，按固定 JSON 路径核对被选项及名称；不展开多行，不在 Python 载入正文。
    """
    card = Revision.card
    selected = or_(
        *(
            and_(
                card[("options", i, "id")].as_string() == Revision.selected_option_id,
                func.trim(card[("options", i, "name")].as_string()) != "",
            )
            for i in range(5)
        )
    )
    return (
        select(Matter.id, Matter.version)
        .join(
            Revision,
            and_(
                Revision.tenant_id == Matter.tenant_id,
                Revision.owner_id == Matter.owner_id,
                Revision.matter_id == Matter.id,
                Revision.version == Matter.version,
            ),
        )
        .where(
            literal(actor.role == "admin"),
            Matter.tenant_id == actor.tenant_id,
            Matter.approver_id == actor.user_id,
            Matter.status == "approved",
            Revision.approver_id == actor.user_id,
            Revision.status == "approved",
            Revision.version >= Matter.shared_from,
            func.trim(card["goal"].as_string()) != "",
            func.trim(card["metric"].as_string()) != "",
            selected,
        )
        .subquery()
    )
