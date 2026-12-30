"""账号注销时由组合根清理。复用只登记，不产生需要跨工作区删除的记忆副本。"""

from sqlalchemy.orm import Session
from app.core import Principal
from .infrastructure import Repository


def clear_lessons(session: Session, actor: Principal) -> int:
    return Repository(session, actor).clear()
