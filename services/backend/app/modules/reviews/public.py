"""复盘资格和注销清理端口；个人记忆由工作区独立管理。"""

from datetime import date
from sqlalchemy.orm import Session
from app.core import Principal
from .application import Reviews
from .infrastructure import Repository


def sharing_expiry(session: Session, actor: Principal, identifier: str, version: int) -> date:
    """返回人工确认的有效期，不向申请方输出任何原件或手工经验正文。"""
    return Reviews(Repository(session, actor)).sharing_expiry(identifier, version)


def clear_reviews(session: Session, actor: Principal) -> int:
    """仅在主体注销事务及其作用域锁内调用，不自行提交。"""
    return Repository(session, actor).clear()
