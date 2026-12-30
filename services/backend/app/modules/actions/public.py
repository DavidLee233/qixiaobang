"""行动公开端口。复盘只取得已验收版本的定位，不读取执行人的任何凭证正文。"""

from dataclasses import dataclass
from sqlalchemy.orm import Session
from app.core import Principal
from .domain import require
from .infrastructure import Repository
from .reminders import sync_action_reminders as sync_action_reminders


@dataclass(frozen=True)
class AcceptedAction:
    action_id: str
    action_version: int
    matter_id: str
    matter_version: int


def accepted_action(session: Session, actor: Principal, identifier: str, *, lock: bool) -> AcceptedAction:
    """复盘针对验收事件，不能以提交、取消或相同标题的另一行动代替。

    已完成为不可变终态。先按本人可见范围定位，正式写入再锁主行、重验在职
    资格和职责。角色兼任时允许本人验收的行动，但普通负责人不继承老板权限。
    """
    row = Repository(session, actor).get(identifier, lock=lock)
    require(
        actor.role == "admin" and row.dispatcher_id == actor.user_id,
        403,
        "review_forbidden",
        "仅派发人可复盘",
    )
    require(row.status == "completed", 409, "review_not_ready", "请先验收行动再复盘")
    return AcceptedAction(row.id, row.version, row.matter_id, row.matter_version)
