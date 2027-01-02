"""指标模块对经营工作台的只读投影。不得从汇总接口回传实绩、出处或个人草稿。"""

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.orm import Session

from app.core import Principal
from .infrastructure import Repository, MetricError


def alert_keys(session: Session, actor: Principal, *, lock: bool = False) -> dict[str, str]:
    """只返回本管理员当前有效的收件箱键，页面不能用旧链接得知后来企业风险。
    版本变化触发新一轮核对；同版重复唤醒不覆盖已读，也不生成多条记录。
    """
    repo = Repository(session, actor)
    try:
        repo.authorize(write=lock)
    except MetricError as exc:
        if exc.status == 403:
            return {}
        raise
    return {
        str(uuid5(NAMESPACE_URL, f"qxb:metric-risk:{actor.tenant_id}:{actor.user_id}:{key}")): risk
        for key, risk in repo.alerts().items()
    }


def sync_metric_reminders(session: Session, actor: Principal) -> int:
    """后台仅处理当前收件人，按工作区、身份的顺序加锁，撤回及降权清理旧提示。
    调用方设置 RLS 并负责提交；读取时再校验当前集合，避免跨扫描周期误用旧告警。
    """
    from app.modules.workspace.action_reminders import MetricReminderInbox

    inbox = MetricReminderInbox(session, actor)
    if actor.role != "admin" and not inbox.has_active():
        return 0
    return inbox.reconcile(alert_keys(session, actor, lock=True) if inbox.lock_and_check() else {})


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
