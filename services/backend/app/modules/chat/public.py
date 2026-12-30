"""账号清理公开端口：只清除本主体生成正文，保留必要用量及账本关联。

仅由已经验证注销请求的工作区清理用例调用，同一事务、同一主体锁，不提交。
共享企业资料由其所属模块决定留存，不按个人注销擅自删除；本模块不导入其私表。
"""

from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core import Principal
from .models import ChatRun


def redact_account(session: Session, actor: Principal) -> int:
    """抹除ChatRun冗余答案；消息正文清理由workspace自己的端口完成。

    不改已结算积分或伪造调用未发生。无答案时可重复执行，返回本次清除数；
    企业与所有者条件都在SQL中应用，防止维护操作扩大到其它现有账号。
    """
    rows = session.scalars(
        select(ChatRun)
        .where(
            ChatRun.tenant_id == actor.tenant_id,
            ChatRun.owner_id == actor.user_id,
            ChatRun.answer.is_not(None),
        )
        .with_for_update()
    )
    count = 0
    for row in rows:
        row.answer = None
        count += 1
    session.flush()
    return count
