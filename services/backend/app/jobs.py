"""持久任务唤醒组合根：本地维护、明确确认的模型诊断及阶段三受控问答。

业务外发与诊断分别启停，默认全部关闭；没有持久意图就不处理。队列不携带
正文或Key，未知结果不会自动重试。运行与额度事实仍由各模块数据库状态决定。
"""

import os
import logging
from collections.abc import Callable
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from celery import Celery
from app.core import engine, Principal
from app.identity import maintenance_subjects
from app.operations import context
from app.modules.commerce.application import cleanup_files
from app.modules.commerce.domain import CommerceError
from app.modules.task_execution.domain import ExecutionError
from app.modules.workspace.domain import WorkspaceError

app = Celery("qxb", broker=os.environ.get("REDIS_URL", "redis://redis:6379/0"))
app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "metric-risk-reminders": {
            "task": "qxb.metric_reminders",
            "schedule": 600.0,
            "options": {"expires": 600},
        },
        "expired-private-resources": {"task": "qxb.maintenance", "schedule": 600.0},
        # 沿用现有本机 Beat，不把行动收件箱和账本、文件清理放进同一事务。
        "action-deadline-reminders": {
            "task": "qxb.action_reminders",
            "schedule": 600.0,
            "options": {"expires": 600},
        },
        "model-admin-diagnostics": {"task": "qxb.model_diagnostics", "schedule": 10.0},
        "chat-runs": {"task": "qxb.chat_runs", "schedule": 10.0},
        "memory-candidates": {"task": "qxb.memory_candidates", "schedule": 10.0},
        "business-task-runs": {"task": "qxb.business_tasks", "schedule": 10.0},
        "intelligence-auto": {"task": "qxb.intelligence_auto", "schedule": 60.0},
        "notification-deliveries": {"task": "qxb.notification_deliveries", "schedule": 15.0},
        "document-ocr": {"task": "qxb.document_ocr", "schedule": 10.0, "options": {"expires": 10}},
    },
)


@app.task(name="qxb.action_reminders")  # type: ignore[untyped-decorator]
def action_reminders() -> dict[str, int]:
    """每十分钟只核对站内提醒，无外发、费用、附件访问或设备入队。

    调度消息不带身份和业务数据。每页取一百个主体，各自独立建立事务级权限；
    同一主体失败整笔回滚，下一轮按当时状态重算。只累计提交成功的新增数，
    异常不回显主体编号、SQL 参数或私有内容。
    """
    from app.modules.actions.public import sync_action_reminders

    return _reminders(sync_action_reminders, "action")


@app.task(name="qxb.metric_reminders")  # type: ignore[untyped-decorator]
def metric_reminders() -> dict[str, int]:
    """独立于行动扫描调度，风险同步失败不会阻塞行动或触发站外推送。"""
    from app.modules.metrics.public import sync_metric_reminders

    return _reminders(sync_metric_reminders, "metric")


def _reminders(sync: Callable[[Session, Principal], int], kind: str) -> dict[str, int]:
    """逐主体单独事务；只记失败类型，避免用户标识、指标和查询参数进入日志。"""
    offset, created, failed = 0, 0, 0
    logger = logging.getLogger(__name__)
    while True:
        try:
            with Session(engine) as session:
                actors = maintenance_subjects(session, offset)
        except Exception as exc:
            logger.warning("%s_reminder_directory_failed error_type=%s", kind, type(exc).__name__)
            failed += 1
            break
        for actor in actors:
            try:
                with Session(engine) as session, session.begin():
                    context(session, actor)
                    count = sync(session, actor)
                created += count
            except Exception as exc:
                logger.warning("%s_reminder_failed error_type=%s", kind, type(exc).__name__)
                failed += 1
        if len(actors) < 100:
            break
        offset += 100
    return {"created": created, "failed": failed}


@app.task(name="qxb.document_ocr", time_limit=80)  # type: ignore[untyped-decorator]
def document_ocr() -> dict[str, int]:
    """唤醒最早等待的一页；无文件内容、用户身份或厂商参数进入消息队列。"""
    from app.modules.document_preview.ocr_worker import process_batch

    return process_batch(lambda: Session(engine))


@app.task(name="qxb.notification_deliveries", time_limit=120)  # type: ignore[untyped-decorator]
def notification_deliveries() -> dict[str, int]:
    """唤醒本地投递事实维护；未选定通道默认零外发，不自动装配真实SDK。"""
    from app.modules.notification_delivery.worker import process_batch

    return process_batch()


@app.task(name="qxb.maintenance")  # type: ignore[untyped-decorator]  # Celery官方包缺类型标注。
def maintenance() -> dict[str, int]:
    """单scheduler每十分钟发起本地回收，向量分批提交，业务与文件清理各自提交。

    仅对账已验签沙盒记录，不发起外部支付、模型、搜索或语音请求。每100主体分页；单用户
    文件系统失败保留删除意图和原配额，其余用户继续，下轮可重试。日志只记录
    失败计数和异常类型，不输出用户、路径、正文或凭据。
    """
    from app.modules.commerce.application import prepare_cleanup
    from app.modules.semantic_memory.public import maintain_batched, maintain_runs

    offset, cleaned, failed = 0, 0, 0
    while True:
        with Session(engine) as session:
            actors = maintenance_subjects(session, offset)
        for actor in actors:
            try:
                # 向量扫描不占用账本锁；各批之间释放工作区锁，允许前台读写和撤权。
                # 部分批次已提交后发生故障时，本主体仍按失败计数，下轮从头复查。
                maintain_batched(lambda: Session(engine), actor)
                with Session(engine) as session, session.begin():
                    context(session, actor)
                    from app.modules.task_execution.public import clean_sources
                    from app.modules.workspace.public import TaskExecutionAccess, clean_report_archives

                    # 先取得所有者与企业来源锁，再接账本账户和有序单位池。
                    # clean_sources 可能先锁账本；反过来调用会与召回发送重验互等。
                    maintain_runs(session, actor)
                    clean_sources(session, actor, TaskExecutionAccess(session, actor))
                    clean_report_archives(session, actor)
                    from app.modules.notification_delivery.public import clean as clean_notifications

                    clean_notifications(session, actor)
                    prepare_cleanup(session, actor)
                    from app.modules.commerce.entitlements import Entitlements
                    from app.modules.commerce.application import Commerce

                    from app.modules.commerce.payments import Payments

                    commerce = Commerce(session, actor, "entitlement-maintenance")
                    Payments(commerce).reconcile_pending()
                    Entitlements(commerce).advance()
                    from app.modules.document_preview.public import expire_drafts

                    expire_drafts(session, actor)
                with Session(engine) as session, session.begin():
                    context(session, actor)
                    completed = int(cleanup_files(session, actor)["cleaned_files"])
                # 提交也可能失败，只有已确认提交的容量回收才能计入成功数。
                cleaned += completed
            except (
                OSError,
                RuntimeError,
                SQLAlchemyError,
                CommerceError,
                WorkspaceError,
                ExecutionError,
            ) as exc:
                # 用量收口的一致性错误同样只中止本主体，不阻塞同页其余主体。
                failed += 1
                logging.getLogger(__name__).warning("maintenance_failed error_type=%s", type(exc).__name__)
        if len(actors) < 100:
            break
        offset += 100
    return {"cleaned_files": cleaned, "failed_owners": failed}


@app.task(name="qxb.model_diagnostics", time_limit=90)  # type: ignore[untyped-decorator]
def model_diagnostics() -> dict[str, int]:
    """持久化意图异步执行，默认无已确认任务且live开关关闭，不调用厂商。

    不向队列发送Key/URL/模型正文；外部请求最多一次，崩溃未知不重试。
    日志仅记录异常类型，避免Celery默认异常回显上游响应/配置对象。
    """
    from app.modules.model_admin.worker import process_one

    try:
        return process_one()
    except Exception as exc:
        logging.getLogger(__name__).warning("model_diagnostic_failed error_type=%s", type(exc).__name__)
        return {"processed": 0, "failed": 1}


@app.task(name="qxb.chat_runs", time_limit=1800)  # type: ignore[untyped-decorator]
def chat_runs() -> dict[str, int]:
    """持久任务唤醒入口；部署默认关闭业务外发，无自动重试和可能收费的重投。"""
    from app.modules.chat.worker import process_batch

    try:
        return process_batch()
    except Exception as exc:
        logging.getLogger(__name__).warning("chat_batch_failed error_type=%s", type(exc).__name__)
        return {"processed": 0, "failed": 1}


@app.task(name="qxb.memory_candidates", time_limit=120)  # type: ignore[untyped-decorator]
def memory_candidates() -> dict[str, int]:
    """处理持久候选：本地规则或本人逐条确认的受管模型意图，不补扫历史。

    调度本身不授予外发；模型须通过独立开关、企业准入、预算和发送许可，
    许可后中断保留未知费用而不重发。部署默认仍关闭，不触发搜索或工具。
    """
    from app.modules.memory_candidates.public import process_batch

    try:
        return process_batch()
    except Exception as exc:
        logging.getLogger(__name__).warning("memory_batch_failed error_type=%s", type(exc).__name__)
        return {"processed": 0, "failed": 1}


@app.task(name="qxb.business_tasks", time_limit=300)  # type: ignore[untyped-decorator]
def business_tasks() -> dict[str, int]:
    """仅唤醒持久任务；默认关闭受管出站，不自动重投未知结果。

    每页 100 主体、每主体 20 任务；各领取与执行事务由 worker 分离。
    任务从身份目录分页选取，队列不携带来源正文或凭据。受管组合根统一检查
    企业允许名单、冻结路由/费率与阶段预算；没有ASR提供方时明确阻塞会议。
    """
    from app.modules.task_execution.public import TaskExecution
    from app.modules.task_usage.worker import process_managed_task
    from app.modules.workspace.public import TaskExecutionAccess

    processed, failed = 0, 0
    try:
        offset = 0
        while True:
            with Session(engine) as session:
                actors = maintenance_subjects(session, offset)
            for actor in actors:
                try:
                    with Session(engine) as session, session.begin():
                        context(session, actor)
                        identifiers = TaskExecution(
                            session, actor, TaskExecutionAccess(session, actor)
                        ).pending()
                except Exception as exc:
                    failed += 1
                    logging.getLogger(__name__).warning(
                        "business_task_scan_failed error_type=%s", type(exc).__name__
                    )
                    continue
                # 目录事务已结束，逐项独立领取。某一项宿主回写失败时，它的执行状态与
                # 预算由内部短事务一并回滚；不能让它挡住同一用户后续已到期的租约。
                # 本轮不再尝试失败项，下一轮基于持久发送许可收尾，绝不在这里重发。
                for identifier in identifiers:
                    try:
                        processed += int(
                            process_managed_task(
                                lambda: Session(engine), actor, identifier, TaskExecutionAccess
                            )
                        )
                    except Exception as exc:
                        failed += 1
                        logging.getLogger(__name__).warning(
                            "business_task_failed error_type=%s", type(exc).__name__
                        )
            if len(actors) < 100:
                break
            offset += 100
    except Exception as exc:
        failed += 1
        logging.getLogger(__name__).warning("business_task_batch_failed error_type=%s", type(exc).__name__)
    return {"processed": processed, "failed": failed}


@app.task(name="qxb.intelligence_auto", time_limit=1800)  # type: ignore[untyped-decorator]
def intelligence_auto() -> dict[str, int]:
    """每分钟只唤醒持久周期；独立开关默认0，不改变既有NAS实际配置。

    查询/Key不进broker；同一时段仅创建一次，未知结果不自动重投。具体业务及
    事务由自动情报模块处理，日志仅保留固定异常类型，不回显第三方载荷。
    """
    from app.modules.intelligence_auto.worker import process_batch

    try:
        return process_batch()
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "intelligence_auto_batch_failed error_type=%s", type(exc).__name__
        )
        return {"created": 0, "processed": 0, "failed": 1}
