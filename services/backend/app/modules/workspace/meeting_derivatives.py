"""会议版本变化的派生索引维护；只清向量，不替用户删除已确认事实。

工作区拥有会议与记忆的来源关系，语义模块拥有向量；跨模块仅经公开门面传ID。
调用者先取得本人scope并完成权属/CAS检查，本模块不提交、不联网、不读音频。
数据库错误必须传播，使会议、更名/删除、分享失效及向量回收整体回滚。
"""

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.semantic_memory.public import invalidate_sources
from .infrastructure import Repository


def invalidate_meeting_vectors(session: Session, actor: Principal, meeting_id: str) -> int:
    """清除当前会议所有状态的已确认记忆派生向量，保留原记忆与历史账务。

    不限召回的24条窗口：窗口外旧缓存也须清理；同时不动手工、消息、其它
    会议或其它主体向量。只取ID、每批256个，不加载会议转写/记忆正文。
    正在事务外执行的语义请求仍通过既有来源版本重验拒绝迟到写回，不能把
    删除缓存视为撤销已发生费用或取消厂商执行的证明。
    """
    repository = Repository(session, actor.tenant_id, actor.user_id)
    return sum(
        invalidate_sources(session, actor, batch) for batch in repository.meeting_memory_ids(meeting_id)
    )
