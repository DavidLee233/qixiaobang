"""注销维护组合根的清理端口，不提供独立 HTTP 删除能力。"""

from sqlalchemy.orm import Session

from app.core import Principal
from .infrastructure import Repository


def clear_summaries(session: Session, actor: Principal) -> int:
    """由已核实注销请求且持有本人工作区锁的调用方提交；返回删除的评价版本数。"""
    return Repository(session, actor).clear()
