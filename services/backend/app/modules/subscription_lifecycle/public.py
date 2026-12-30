"""生命周期唯一公开门面：仅沙盒、无 HTTP/支付回调/自动任务注册。

上层须提供可信主体并设置事务 RLS；变更需明确执行人/原因。CycleCredits 由
commerce 所有者装配，必须绑定当前 Session/主体。未装配明确拒绝，不回落永久
grant，不读取密钥或部署文件，也不以订单待支付状态推测会员有效性。
"""

from datetime import datetime, timezone
import os

from sqlalchemy.orm import Session

from app.core import Principal
from .application import Lifecycle
from .domain import Plan
from .infrastructure import Repository
from .ports import CycleCredits, Row


def sandbox_enabled() -> bool:
    """与现有沙盒双开关口径一致，只读非秘密枚举，不加载任何 .env 文件。"""
    return os.environ.get("APP_ENV") in {"dev", "test"} and os.environ.get("COMMERCE_SANDBOX") == "1"


def current_time() -> datetime:
    return datetime.now(timezone.utc)


class SubscriptionLifecycleAccess:
    def __init__(self, session: Session, actor: Principal, credits: CycleCredits | None = None):
        self.session, self.actor, self.credits = session, actor, credits

    def service(self) -> Lifecycle:
        # 每次调用重验沙盒开关，不能靠长期实例绕过禁用后的发放限制。
        return Lifecycle(Repository(self.session, self.actor), self.credits, sandbox=sandbox_enabled())

    def enroll(self, key: str, plan: Plan, *, executor: str, reason: str, at: datetime | None = None) -> Row:
        """维护端口专用，不应直接暴露给成员 HTTP；调用方自行授权维护操作者。"""
        return self.service().enroll(key, plan, at=at or current_time(), executor=executor, reason=reason)

    def get(self, subscription_id: str) -> Row:
        return self.service().get(subscription_id)

    def reconcile(self, subscription_id: str, *, at: datetime | None = None) -> Row:
        return self.service().reconcile(subscription_id, at=at or current_time())

    def process_due(self, *, at: datetime | None = None, limit: int = 100) -> Row:
        return self.service().process_due(at=at or current_time(), limit=limit)

    def cancel(
        self,
        subscription_id: str,
        version: int,
        key: str,
        *,
        executor: str,
        reason: str,
        at: datetime | None = None,
    ) -> Row:
        return self.service().cancel(
            subscription_id, version, key, at=at or current_time(), executor=executor, reason=reason
        )

    def entitlements(
        self, *, at: datetime | None = None, limit: int = 100, after: str | None = None
    ) -> list[Row]:
        return self.service().entitlements(at=at or current_time(), limit=limit, after=after)
