"""自动情报的纯规则与持久值对象；公开关键词与企业私有正文严格分开。

周期以UTC执行，错过时段不补跑。许可后的采集结果未知不能自动重投；调度
授权的代次、查询和观察窗口固定在扫描意图里，不能由队列或厂商响应改写。
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import re
from typing import Any


class AutoError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


def require(condition: bool, code: str, status: int = 409) -> None:
    if not condition:
        raise AutoError(code, status)


def now() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime) -> datetime:
    """SQLite合成夹具丢失tzinfo时按UTC还原；生产列始终为带时区时间。"""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def public_queries(values: object, *, enabled: bool) -> tuple[str, ...]:
    """只接受明确的公开关键词，不自动抽取或改写企业档案/对话/关注正文。

    结构筛查拒绝明显URL、邮箱、电话号码、身份证及常见Key/令牌形状，不能证明
    任意自然语言均无秘密；因此启用还必须有本次用户的独立公开检索确认。
    """
    require(isinstance(values, (list, tuple)), "invalid_public_queries", 422)
    assert isinstance(values, (list, tuple))
    require((1 if enabled else 0) <= len(values) <= 3, "invalid_public_queries", 422)
    result = []
    for value in values:
        require(isinstance(value, str), "invalid_public_queries", 422)
        assert isinstance(value, str)
        query = value.strip()
        require(0 < len(query) <= 160, "invalid_public_queries", 422)
        require(
            re.search(r"[:：][/／]{2}|@|[\x00-\x1f\x7f]|\d{11,}|\bsk[-_]|\beyJ[A-Za-z0-9_-]{10,}", value)
            is None,
            "unsafe_public_query",
            422,
        )
        require(query not in result, "duplicate_public_query", 422)
        result.append(query)
    return tuple(result)


@dataclass
class Schedule:
    version: int = 0
    enabled: bool = False
    interval_hours: int = 24
    queries: tuple[str, ...] = field(default=(), repr=False)
    authorization_stamp: str = field(default="", repr=False)
    next_run_at: datetime | None = None
    attention: str | None = None

    def view(self, deployment_ready: bool) -> dict[str, Any]:
        return {
            "version": self.version,
            "enabled": self.enabled,
            "interval_hours": self.interval_hours,
            "queries": list(self.queries),
            "next_run_at": self.next_run_at,
            "attention": self.attention,
            "deployment_ready": deployment_ready,
        }


@dataclass
class Scan:
    id: str
    schedule_version: int
    slot_key: str = field(repr=False)
    authorization_stamp: str = field(repr=False)
    config_stamp: str = field(repr=False)
    queries: tuple[str, ...] = field(repr=False)
    since: datetime
    until: datetime
    created_at: datetime
    version: int = 1
    status: str = "queued"
    lease_token: str | None = field(default=None, repr=False)
    lease_until: datetime | None = None
    dispatched: bool = False
    requests: int = 0
    source_count: int = 0
    task_id: str | None = None
    reason: str | None = None

    def view(self) -> dict[str, Any]:
        # 不暴露查询快照、许可、代次或来源正文；任务成果由原接口独立验权。
        return {
            "id": self.id,
            "status": self.status,
            "created_at": self.created_at,
            "task_id": self.task_id,
            "reason": self.reason,
            "source_count": self.source_count,
        }


@dataclass(frozen=True)
class Evidence:
    id: str
    scan_id: str
    title: str = field(repr=False)
    content: str = field(repr=False)
    url: str = field(repr=False)
    published_at: datetime
    fetched_at: datetime
    fingerprint: str = field(repr=False)
