"""沙盒月度/年度订阅的纯规则；不解释付款，不管理商业余额。

年度有效期和每月额度分开。自然月按 UTC 原始日锚定，短月截到月末，下一月
重新使用原始锚点，避免 1 月 31 日经过 2 月后永久漂移到 28 日。区间左闭右开，
错过的整月不补发已经过期的额度；延期执行只发当时仍有效的一个周期。
"""

import calendar
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any


class LifecycleError(Exception):
    """稳定本地错误，不带个人资料、数据库 URL、支付凭据或上游响应。"""

    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


def require(condition: bool, code: str, status: int = 409) -> None:
    if not condition:
        raise LifecycleError(code, status)


def utc(value: datetime) -> datetime:
    """入口只接受带时区时间，不猜测用户本地时区；比较与落库统一 UTC。"""
    require(
        isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None,
        "INVALID_TIMESTAMP",
        422,
    )
    return value.astimezone(timezone.utc)


def month_at(anchor: datetime, offset: int) -> datetime:
    """从原始起点计算自然月，保留时分秒及微秒；不按 30 天近似月份。"""
    anchor = utc(anchor)
    serial = anchor.year * 12 + anchor.month - 1 + offset
    year, month0 = divmod(serial, 12)
    require(1 <= year <= 9999, "INVALID_PERIOD", 422)
    month = month0 + 1
    return anchor.replace(year=year, month=month, day=min(anchor.day, calendar.monthrange(year, month)[1]))


def audit_text(value: str, maximum: int) -> None:
    require(
        isinstance(value, str) and bool(value.strip()) and len(value) <= maximum and "\x00" not in value,
        "INVALID_AUDIT",
        422,
    )
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        raise LifecycleError("INVALID_AUDIT", 422) from None


def request_key(value: str) -> None:
    audit_text(value, 100)


def digest(payload: dict[str, Any]) -> str:
    """请求内容一致性标识，仅用于同键冲突检测，不作为授权或支付证明。"""
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Plan:
    """服务端明确登记的沙盒计划，无价格/付款状态/永久扩容字段。"""

    starts_at: datetime
    months: int
    monthly_points: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "starts_at", utc(self.starts_at))
        require(type(self.months) is int and self.months in {1, 12}, "INVALID_TERM", 422)
        require(type(self.monthly_points) is int and 1 <= self.monthly_points <= 10**9, "INVALID_POINTS", 422)
        month_at(self.starts_at, self.months)

    @property
    def ends_at(self) -> datetime:
        return month_at(self.starts_at, self.months)

    def period(self, index: int) -> tuple[datetime, datetime]:
        require(type(index) is int and 0 <= index < self.months, "INVALID_PERIOD", 422)
        return month_at(self.starts_at, index), month_at(self.starts_at, index + 1)


@dataclass(frozen=True)
class CycleGrant:
    """传给绑定当前主体的本地账本端口；不得作为支付或厂商请求。

    idempotency_key 必须在 commerce 中与输入一同持久去重；expires_at 到期后
    未消费额度不可使用，已 held 的用量仍依原预算结算，不能因到期自动退为免费。
    """

    subscription_id: str
    index: int
    points: int
    starts_at: datetime
    expires_at: datetime

    @property
    def idempotency_key(self) -> str:
        return f"subscription-cycle:{self.subscription_id}:{self.index}"
