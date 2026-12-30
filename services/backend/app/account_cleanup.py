"""账号维护组合根：统一调用各模块公开清理端口，事务始终由维护用例拥有。"""

from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.chat.public import redact_account
from app.modules.knowledge.public import redact_private_account


def redact_ai_data(session: Session, actor: Principal) -> dict[str, int]:
    """必须在确认注销及本人作用域锁之后调用；不触碰共享材料或外部服务。"""
    # 运行时装配，避免 operations.context -> 本组合根 -> 候选 public -> operations
    # 的导入环。公开清理端口只清本主体候选正文，不恢复注销主体处理权。
    from app.modules.memory_candidates.public import redact_account as redact_candidates
    from app.modules.task_execution.public import clean_sources
    from app.modules.workspace.public import TaskExecutionAccess, clean_report_archives
    from app.modules.intelligence_auto.public import redact_account as redact_intelligence
    from app.modules.semantic_memory.public import invalidate
    from app.modules.notification_delivery.public import revoke_account as revoke_notifications
    from app.modules.matters.public import clear_owned
    from app.modules.reviews.public import clear_reviews
    from app.modules.lessons.public import clear_lessons
    from app.modules.summaries.public import clear_summaries

    return {
        "business_lessons": clear_lessons(session, actor),
        "business_summaries": clear_summaries(session, actor),
        "business_reviews": clear_reviews(session, actor),
        "business_matters": clear_owned(session, actor),
        "notification_devices": revoke_notifications(session, actor),
        "semantic_vectors": invalidate(session, actor),
        "chat_answers": redact_account(session, actor),
        "private_knowledge": redact_private_account(session, actor),
        "memory_candidates": redact_candidates(session, actor),
        "intelligence_sources": redact_intelligence(session, actor),
        "task_results": clean_sources(session, actor, TaskExecutionAccess(session, actor), all_records=True),
        "report_archives": clean_report_archives(session, actor, all_records=True),
    }
