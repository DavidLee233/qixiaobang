"""经营行动的截止日提示。定时器只唤醒核对，不能凭上一次扫描结果或旧参与人列表发通知。"""

from datetime import date, timedelta
import json
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from app.identity import User
from app.modules.workspace.action_reminders import ActionReminderInbox
from .domain import today
from .infrastructure import Repository
from .models import Action


def _key(actor: Principal, action_id: str, due: date, stage: str) -> str:
    """一次授权范围内每个截止日只提醒三个阶段；逾期不按天重复催办。

    不使用行动版本，否则普通进度更新也会重发。延期以新截止日重新开始，
    转派以新收件人独立计数。编号只用于通知主键，不能兑换行动访问权限。
    """
    parts = [actor.tenant_id, actor.user_id, action_id, due.isoformat(), stage]
    return str(uuid5(NAMESPACE_URL, "qxb:action-deadline:" + json.dumps(parts, separators=(",", ":"))))


def sync_action_reminders(session: Session, actor: Principal) -> int:
    """同步本人全部未终结行动的站内提醒，返回新建数；调用方建立本人 RLS 上下文并提交。

    沿用行动列表可见性：仅当前负责人或仍有管理权的原派发人，同一人兼任只出现一次。
    负责人离职不妨碍派发人接收催办后转派。与原事项、附件、情报订阅和设备投递无关。
    只读取行动编号和截止日；每次工作区同步都会撤下不再符合当前条件的旧提醒。
    """
    inbox = ActionReminderInbox(session, actor)
    candidates = (
        Repository(session, actor)
        .visible()
        .with_only_columns(Action.id, Action.due_date)
        .where(Action.status.in_(("todo", "in_progress", "blocked", "pending_review")))
    )
    # 没有候选且没有待撤下提醒的主体无需创建工作区锁行。预查与并发变更相交
    # 至多推迟到下一轮；预查命中后必须重新查询，绝不能直接采用锁前的编号。
    horizon = today() + timedelta(days=1)
    if session.execute(candidates.where(Action.due_date <= horizon).limit(1)).first() is None:
        if not inbox.has_active():
            return 0

    if not inbox.lock_and_check():
        return inbox.reconcile({})

    # 依次锁本人工作区、按编号排列的行动、本人身份，与事件更新一致。等待行锁后
    # 数据库会重验参与人与截止日条件，避免旧负责人拿到转派后的新提醒。
    day = today()
    rows = session.execute(
        candidates.where(Action.due_date <= day + timedelta(days=1))
        .order_by(Action.id)
        .with_for_update(read=True)
    ).all()
    role = session.scalar(
        select(User.role)
        .where(User.tenant_id == actor.tenant_id, User.id == actor.user_id, User.active.is_(True))
        .with_for_update(read=True)
    )
    if role is None:
        return inbox.reconcile({})
    if role != actor.role or today() != day:
        # 身份目录分页后恰遇变更或跨北京午夜，不以旧上下文发布，也不误撤新一轮记录。
        # 下一轮使用新的角色与日历日重新核对。
        return 0
    desired: dict[str, str] = {}
    for identifier, due in rows:
        stage = "overdue" if due < day else "today" if due == day else "upcoming"
        desired[_key(actor, identifier, due, stage)] = stage
    return inbox.reconcile(desired)
