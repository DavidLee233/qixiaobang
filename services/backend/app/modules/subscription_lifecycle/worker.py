"""可接线的沙盒维护 worker，默认没有 scheduler 注册和数据库/支付连接。

组合根显式传入测试数据库 engine、主体枚举、RLS 上下文函数和本地账本工厂。
每主体一事务：领取/发放/回执一起提交，失败整批回滚；其他主体继续。重复唤醒
不构造新订阅、不扣钱，所有事实来自自有计划和账本周期唯一键。
"""

from collections.abc import Callable, Iterable
from datetime import datetime
from itertools import islice
import logging
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core import Principal
from .domain import require
from .ports import CycleCredits
from .public import SubscriptionLifecycleAccess, current_time, sandbox_enabled

CreditsFactory = Callable[[Session, Principal], CycleCredits]
Context = Callable[[Session, Principal], Any]


def process_batch(
    engine: Engine,
    actors: Iterable[Principal],
    credits_factory: CreditsFactory,
    context: Context,
    *,
    at: datetime | None = None,
    owner_limit: int = 100,
    contract_limit: int = 100,
) -> dict[str, int]:
    """仅本机同事务账本，不做网络重试或自动续费；调用方负责下一页主体游标。

    失败只记录异常类型/计数，不输出用户、原因、请求对象或数据库凭据。没有
    已登记计划不会自动建计划。禁用沙盒时连 actors 迭代/数据库连接都不执行。
    """
    require(type(owner_limit) is int and 1 <= owner_limit <= 100, "INVALID_LIMIT", 422)
    require(type(contract_limit) is int and 1 <= contract_limit <= 100, "INVALID_LIMIT", 422)
    counters = {
        "processed_owners": 0,
        "failed_owners": 0,
        "processed": 0,
        "granted": 0,
        "skipped": 0,
        "expired": 0,
    }
    if not sandbox_enabled():
        return counters
    effective_time = at or current_time()
    for actor in islice(actors, owner_limit):
        try:
            with Session(engine) as session, session.begin():
                context(session, actor)
                credits = credits_factory(session, actor)
                result = SubscriptionLifecycleAccess(session, actor, credits).process_due(
                    at=effective_time, limit=contract_limit
                )
            counters["processed_owners"] += 1
            for key in ("processed", "granted", "skipped", "expired"):
                counters[key] += result[key]
        except Exception as exc:
            counters["failed_owners"] += 1
            logging.getLogger(__name__).warning(
                "subscription_lifecycle_failed error_type=%s", type(exc).__name__
            )
    return counters
