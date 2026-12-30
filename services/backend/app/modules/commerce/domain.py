"""不依赖框架的商业规则；积分、金额及字节均使用整数。"""

from datetime import datetime, timezone


class CommerceError(Exception):
    """稳定业务错误，由 HTTP 入口映射；抛出后请求事务整体回滚。"""

    def __init__(self, code: str, status: int = 409):
        self.code = code
        self.status = status
        super().__init__(code)


def now() -> datetime:
    return datetime.now(timezone.utc)


def aware(value: datetime) -> datetime:
    """SQLite 顺序测试不保留时区；生产 PostgreSQL timestamptz 直接保留 UTC。"""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def positive(value: int) -> None:
    if isinstance(value, bool) or value <= 0 or value > 2**60:
        raise CommerceError("INVALID_AMOUNT", 422)
