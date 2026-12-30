"""仅提供本人最新复盘的进度和验收版本；不向驾驶舱传递经验、条件、记忆编号等私有信息。"""

from sqlalchemy import func, select
from sqlalchemy.sql import Subquery

from app.core import Principal
from .models import ReviewVersion as Review


def latest_reviews(actor: Principal) -> Subquery:
    """先按本人行动取最新版本，保留终态给调用方判断，不能把已处理误判为尚未开始。"""
    scope = (Review.tenant_id == actor.tenant_id, Review.owner_id == actor.user_id)
    latest = (
        select(Review.action_id, func.max(Review.version).label("version"))
        .where(*scope)
        .group_by(Review.action_id)
        .subquery()
    )
    return (
        select(Review.action_id, Review.action_version, Review.status, Review.updated_at)
        .join(latest, (Review.action_id == latest.c.action_id) & (Review.version == latest.c.version))
        .where(*scope)
        .subquery()
    )
