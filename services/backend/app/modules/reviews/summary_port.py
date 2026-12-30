"""仅向同一批准轮次的派发人提供单行动复盘的指标，绝不返回个人经验、分析或记忆引用。"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import Principal
from .models import ReviewVersion as Row


def review_metrics(
    session: Session, actor: Principal, completed: dict[str, int]
) -> dict[str, dict[str, Any]]:
    """输入为授权行动端口已经核实的已验收编号和版本。调用方持有事项锁，整批读取一致。

    先求本人最新版本，随后比对验收版本；不在聚合前过滤状态，避免退回历史结论。
    分批限制 SQL 参数数目，不限制行动总数。数据库只投影输出字段，避免载入整份原文。
    """
    result: dict[str, dict[str, Any]] = {}
    scope = (Row.tenant_id == actor.tenant_id, Row.owner_id == actor.user_id)
    fields = ("indicator", "unit", "target", "actual", "variance", "direction", "period_start", "period_end")
    ids = list(completed)
    for offset in range(0, len(ids), 400):
        latest = (
            select(Row.action_id, func.max(Row.version).label("version"))
            .where(*scope, Row.action_id.in_(ids[offset : offset + 400]))
            .group_by(Row.action_id)
            .subquery()
        )
        stmt = (
            select(
                Row.action_id,
                Row.action_version,
                Row.version,
                Row.status,
                *(Row.data[key].as_string().label(key) for key in fields),
                Row.data["met"].as_boolean().label("met"),
            )
            .join(latest, (Row.action_id == latest.c.action_id) & (Row.version == latest.c.version))
            .where(*scope)
        )
        for record in session.execute(stmt).mappings():
            item = dict(record)
            identifier = item.pop("action_id")
            if item.pop("action_version") == completed[identifier]:
                result[identifier] = item
    return result
