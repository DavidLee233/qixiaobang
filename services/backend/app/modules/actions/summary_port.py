"""向综合复盘提供整轮行动的最小投影，不开放按任意行动编号查找的能力。"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from .infrastructure import Repository
from .models import Action


@dataclass(frozen=True)
class ActionSlice:
    action_id: str
    version: int
    title: str
    status: str
    progress: int


def dispatched_actions(
    session: Session, actor: Principal, matter_id: str, matter_version: int, *, lock: bool
) -> list[ActionSlice]:
    """调用方已锁定并核实当前批准版本。禁止套用参与人列表，避免混入本人负责的其他派工。

    同一事项锁排斥新增派发，已有行动的进度变更却不依赖事项锁。提交评价时按编号
    锁住整轮行动，再复核在职管理员身份，与单行动复盘保持一致的锁顺序。读取只需
    一条查询取全量行动；即使没有行动，也必须核验当前身份，不能仅凭会话中的角色。
    """
    stmt = (
        select(Action.id, Action.version, Action.title, Action.status, Action.progress)
        .where(
            Action.tenant_id == actor.tenant_id,
            Action.dispatcher_id == actor.user_id,
            Action.matter_id == matter_id,
            Action.matter_version == matter_version,
        )
        .order_by(Action.id)
    )
    if lock:
        stmt = stmt.with_for_update(read=True)
    rows = session.execute(stmt).all()
    Repository(session, actor).members(actor.user_id)
    return [ActionSlice(*row) for row in rows]
