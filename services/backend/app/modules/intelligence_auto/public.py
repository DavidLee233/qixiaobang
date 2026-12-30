"""自动情报公开门面：复用调用事务/RLS身份，不提交或装配外部服务。"""

from collections.abc import Callable
from datetime import datetime
from sqlalchemy.orm import Session
from app.core import Principal
from .application import Service
from .domain import AutoError, now
from .infrastructure import Repository
from .ports import Access

__all__ = ["Automation", "AutoError", "redact_account"]


class Automation(Service):
    def __init__(
        self,
        session: Session,
        actor: Principal,
        *,
        access: Access | None = None,
        clock: Callable[[], datetime] = now,
    ):
        from app.modules.workspace.public import IntelligenceAccess

        super().__init__(Repository(session, actor), access or IntelligenceAccess(session, actor), clock)


def redact_account(session: Session, actor: Principal) -> int:
    """只能从已确认注销且持scope锁的账号维护调用，保留无正文许可/幂等事实。"""
    return Repository(session, actor).redact()
