"""指标模块对经营工作台的只读投影。不得从汇总接口回传实绩、出处或个人草稿。"""

from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from .infrastructure import Repository


def current_risks(session: Session, actor: Principal, page: int, size: int) -> dict[str, Any]:
    """总览及重大风险共用同一 SQL 快照，翻页或查询空页也返回完整总览。"""
    repo = Repository(session, actor)
    repo.authorize()
    result = repo.page(page, size, "critical", latest_period=True)
    result["items"] = [
        {
            "id": row.id,
            "title": row.name,
            "version": row.version,
            "status": row.risk,
            "updated_at": row.created_at,
            "period_end": row.period_end,
        }
        for row in result["items"]
    ]
    return result
