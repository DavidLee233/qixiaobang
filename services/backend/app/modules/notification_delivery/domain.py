"""与厂商无关的通知规则：明确拒收才重试，未知不盲目重发。

领域对象不依赖 HTTP/ORM/SDK；设备令牌只存在于短生命周期的受信信封，
repr 永不包含它。received/opened 是登录客户端自报事实，不冒充硬件证明。
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal


def now() -> datetime:
    return datetime.now(UTC)


def instant(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class DeliveryError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


def require(condition: object, code: str, status: int = 409) -> None:
    if not condition:
        raise DeliveryError(code, status)


@dataclass(frozen=True)
class Envelope:
    """只出站通用通知及关联编号；稳定幂等键不随重试改变。"""

    delivery_id: str
    attempt_id: str
    notification_id: str
    device_id: str
    channel: str
    token: str = field(repr=False)
    title: str = "企小帮有新提醒"


@dataclass(frozen=True)
class Outcome:
    """适配器只能报告可证明的受理/拒收，不能仅凭 HTTP 200 宣称已送达。

    retryable 需通道明确保证本次未受理（如本地许可前限流/通道明确拒收）。
    连接断开、超时、格式不明统一 unknown；不复制上游消息或敏感 ID。
    """

    state: Literal["accepted", "retryable", "rejected", "invalid_token", "unknown"]

    def __post_init__(self) -> None:
        require(
            self.state in {"accepted", "retryable", "rejected", "invalid_token", "unknown"}, "invalid_outcome"
        )


def retry_at(attempts: int, at: datetime) -> datetime | None:
    """一次初发加两次明确未受理的重试；无无限循环或 SDK 隐式重投。"""
    return at + timedelta(seconds=(30, 120)[attempts - 1]) if 1 <= attempts < 3 else None
