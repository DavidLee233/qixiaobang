"""生命周期应用端口：本地同事务账本与仓储，禁止外部 IO/隐式提交。

主整合需由 commerce 所有者实现 CycleCredits，不能由生命周期适配器越权写其
私表。guard_owner 先锁原账户，随后才锁生命周期订阅，避免并行任务在多订阅
间持订阅锁等待账本、又被另一事务反向等待。scope 和 transaction 必须匹配。
"""

from datetime import datetime
from typing import Any, Protocol

from .domain import CycleGrant

Row = dict[str, Any]


class CycleCredits(Protocol):
    """可信、仅本地数据库的端口；网络提供方、永久 grant 都不能替代此端口。"""

    transaction: object
    scope: tuple[str, str]

    def guard_owner(self) -> None:
        """先锁当前本人 commerce_account 至外层提交；无文件清理/推荐领奖副作用。"""
        ...

    def grant_cycle(self, grant: CycleGrant) -> str:
        """按唯一键同事务创建有到期时间的沙盒批次和 grant 流水，返回批次 ID。

        必须校验同键同输入；不改订单、不扣钱、不加容量、不自动续订、不释放 held。
        异常向外传播使生命周期与账本一同回滚；不能内部 commit 或异步记账。
        """
        ...


class Store(Protocol):
    transaction: object
    scope: tuple[str, str]

    def enroll(self, key: str, fingerprint: str, values: Row, result: Row) -> Row: ...
    def get(self, subscription_id: str, *, locked: bool = False) -> Row: ...
    def update(self, subscription_id: str, values: Row) -> Row: ...
    def cycles(self, subscription_id: str) -> list[Row]: ...
    def add_cycle(self, subscription_id: str, values: Row) -> Row: ...
    def due(self, at: datetime, limit: int) -> list[str]: ...
    def entitlements(self, at: datetime, limit: int, after: str | None) -> list[Row]: ...
