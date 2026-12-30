"""通知投递公开门面；同事务入队和生命周期清理，不启动真实SDK。"""

from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.workspace.public import NotificationAccess
from .application import Notifications
from .infrastructure import Repository


def service(session: Session, actor: Principal) -> Notifications:
    """默认没有厂商通道，测试/后续明确选型仅在受信组合根注入适配器。"""
    return Notifications(Repository(session, actor), NotificationAccess(session, actor))


def enqueue(session: Session, actor: Principal, notification_id: str) -> int:
    return service(session, actor).enqueue(notification_id)


def revoke_account(session: Session, actor: Principal) -> int:
    return service(session, actor).revoke_all()


def clean(session: Session, actor: Principal) -> int:
    return service(session, actor).clean()
