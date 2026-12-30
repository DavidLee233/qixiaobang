"""持久投递驱动：领取/授权/终结短事务，通道调用在事务外。

默认不装配真实通道，不看请求URL/厂商Key。生产SDK须后续明确选型；测试用
同一个真实驱动注入合成Channel。任何不明异常只记unknown，不泄露上游信息。
"""

from collections.abc import Callable, Mapping
from datetime import datetime
from sqlalchemy.orm import Session
from app.core import Principal
from app.operations import context
from app.modules.workspace.public import NotificationAccess
from .application import Access, Notifications
from .domain import Outcome, now
from .infrastructure import Repository
from .ports import Channel


def process_one(
    session_factory: Callable[[], Session],
    actor: Principal,
    identifier: str,
    channels: Mapping[str, Channel],
    *,
    access_factory: Callable[[Session, Principal], Access] = NotificationAccess,
    set_context: Callable[[Session, Principal], object] = context,
    clock: Callable[[], datetime] = now,
) -> bool:
    def service(session: Session) -> Notifications:
        set_context(session, actor)
        return Notifications(Repository(session, actor), access_factory(session, actor), clock=clock)

    with session_factory() as session, session.begin():
        envelope = service(session).prepare(identifier, tuple(channels))
    if envelope is None:
        return False
    with session_factory() as session, session.begin():
        authorized = service(session).authorize(envelope)
    if not authorized:
        return True
    try:
        outcome = channels[envelope.channel].send(envelope)
        if not isinstance(outcome, Outcome):
            outcome = Outcome("unknown")
    except Exception:
        outcome = Outcome("unknown")
    with session_factory() as session, session.begin():
        service(session).finalize(envelope, outcome)
    return True


def process_batch() -> dict[str, int]:
    """本地定时维护；每100身份/每主体20项，没有配置通道时零外发。

    队列只唤醒，不带token/正文。单主体失败隔离到下一轮，不使用Celery自动
    重试。数据库领取状态决定是否可以发送，绝不凭任务返回值重投。
    """
    import logging
    from app.core import engine
    from app.identity import maintenance_subjects

    processed, failed, offset = 0, 0, 0
    channels: dict[str, Channel] = {}
    while True:
        with Session(engine) as session:
            actors = maintenance_subjects(session, offset)
        for actor in actors:
            try:
                with Session(engine) as session, session.begin():
                    context(session, actor)
                    current = Notifications(Repository(session, actor), NotificationAccess(session, actor))
                    # 每轮只清到期设备并取20个待发/租约恢复项；历史受理记录
                    # 的全量来源清理由十分钟维护任务负责，不每15秒重读历史。
                    current.expire_devices()
                    identifiers = current.store.due(now())
                for identifier in identifiers:
                    processed += int(process_one(lambda: Session(engine), actor, identifier, channels))
            except Exception as exc:
                failed += 1
                logging.getLogger(__name__).warning(
                    "notification_delivery_failed error_type=%s", type(exc).__name__
                )
        if len(actors) < 100:
            break
        offset += 100
    return {"processed": processed, "failed_owners": failed}
