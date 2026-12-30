"""纯业务规则。验收通过只表示任务完成；指标是否达成必须用人填写的同口径实绩判断。"""

from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, localcontext
from typing import Literal

Direction = Literal["at_least", "at_most"]
NextStep = Literal["continue", "adjust", "stop", "redecide"]
ReviewStatus = Literal["pending", "confirmed", "dismissed"]


class ReviewError(Exception):
    """业务中断触发请求事务回滚；错误信息不得带上指标、凭证和经营经验。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def require(ok: bool, status: int, code: str, message: str) -> None:
    if not ok:
        raise ReviewError(status, code, message)


def today() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


def validate_period(start: date, end: date, expiry: date) -> None:
    """只接受已经发生的经营结果。经验有效期与观测周期是两个概念。"""
    now = today()
    require(start <= end <= now, 422, "invalid_period", "请核对起止日期，复盘期间不能晚于北京时间今天")
    require(expiry >= now, 422, "invalid_expiry", "经验有效期不能早于北京时间今天")


def compare(target: str, actual: str, direction: Direction) -> tuple[str, bool]:
    """按输入单位计算实际减目标，零目标也可用；越低越好时负差反而表示达标。

    接口限制每值最多 12 位整数、6 位小数。独立精度留足差值进位，不引入
    浮点误差或百分比除零；去尾零只影响差值展示，不改写人填的原始精度。
    """
    with localcontext() as ctx:
        ctx.prec = 24
        difference = Decimal(actual) - Decimal(target)
        met = difference >= 0 if direction == "at_least" else difference <= 0
        return (format(difference.normalize(), "f") if difference else "0"), met
