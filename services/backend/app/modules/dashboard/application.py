"""工作台用例：按请求聚合只读摘要，不建第二份业务状态、不驱动任务执行。"""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.metrics.public import current_risks
from app.modules.workspace.dashboard_signals import recent_changes
from .operations import authorize, operations, overview_operations
from .schemas import Section

BUSINESS_ZONE = timezone(timedelta(hours=8))
PREVIEW = 5


def now() -> datetime:
    """统一取请求观察时间；跨北京午夜的查询也只计算一次业务日。"""
    return datetime.now(UTC)


class Dashboard:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def overview(self) -> dict[str, Any]:
        """各栏共享一个请求事务和业务日。健康度与重大风险同快照，三类待办同快照。

        情报来源可能需等待工作区授权锁，放到最后读取并复核当前角色。任一栏读取失败
        均交给请求层回滚，避免把查询失败显示为无风险。响应不产生已读或处理副作用。
        """
        authorize(self.session, self.actor)
        stamp = now()
        day = stamp.astimezone(BUSINESS_ZONE).date()
        risks = current_risks(self.session, self.actor, 1, PREVIEW)
        result = {
            "as_of": stamp,
            "business_date": day,
            "health": risks.pop("health"),
            "risks": risks,
            **overview_operations(self.session, self.actor, day, PREVIEW),
            "intelligence": recent_changes(self.session, self.actor, 1, PREVIEW),
        }
        authorize(self.session, self.actor)
        return result

    def section(self, section: Section, page: int, size: int) -> dict[str, Any]:
        """翻页只重读目标栏；页码不是授权凭证，权限变化后不得继续读旧页。"""
        authorize(self.session, self.actor)
        if section == "risks":
            result = current_risks(self.session, self.actor, page, size)
            result.pop("health")
        elif section == "intelligence":
            result = recent_changes(self.session, self.actor, page, size)
        else:
            day = now().astimezone(BUSINESS_ZONE).date()
            result = operations(self.session, self.actor, section, day, page, size)
        authorize(self.session, self.actor)
        return result
