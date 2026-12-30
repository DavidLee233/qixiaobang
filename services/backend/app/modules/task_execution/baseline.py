"""跨周期事实的纯技术规则，不调用模型、数据库或网络。

模型只抽取当前网页中逐字可定位的数值观察；历史前值由服务端提供。主体、
指标、期间、单位和发布站点共同定义口径，禁止换期、换单位或换站点比较。
这证明定位/口径/时间门槛，不证明网页真实或模型正确理解业务语义。
"""

from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
import re
from typing import Any
from urllib.parse import urlsplit

from .domain import Snapshot, digest, require
from .intelligence import normalized, terms, text


@dataclass(frozen=True)
class Fact:
    """一次有来源定位的观察；只持久化必要引文，不复制网页全文或私有背景。"""

    subject: str
    metric: str
    period: str
    unit: str
    value: str
    publisher: str
    observed_at: str
    source_id: str
    quote: str

    @property
    def key(self) -> str:
        return digest(
            [normalized(getattr(self, k)) for k in ("publisher", "subject", "metric", "period", "unit")]
        )

    @property
    def number(self) -> Decimal:
        # validate已拒绝指数、NaN/Infinity及超长输入，避免不受控精度/指数开销。
        return Decimal(self.value)

    def data(self) -> dict[str, Any]:
        return asdict(self)


def validate(snapshot: Snapshot, payload: dict[str, Any]) -> None:
    """协议坏响应整体拒绝；合法但定位/相关性不足的观察留给extract抑制。"""
    require(set(payload) == {"observations"}, "invalid_provider_result", 422)
    rows = payload["observations"]
    require(isinstance(rows, list) and len(rows) <= 64, "invalid_provider_result", 422)
    allowed = {f"s{i}" for i in range(1, len(snapshot.sources) + 1)}
    for row in rows:
        require(
            isinstance(row, dict)
            and set(row) == {"subject", "metric", "period", "unit", "value", "source_id", "quote"},
            "invalid_provider_result",
            422,
        )
        for key, limit in (
            ("subject", 120),
            ("metric", 120),
            ("period", 80),
            ("unit", 40),
            ("value", 60),
            ("quote", 1000),
        ):
            text(row[key], limit)
            # 共用text检查trim后的可见正文；观察协议还约束原始传输长度，
            # 否则首尾空格/换行可绕过字段限额并放大持久化引文与摘要。
            require(len(row[key]) <= limit, "invalid_provider_result", 422)
        require(
            isinstance(row["source_id"], str) and row["source_id"] in allowed, "invalid_provider_result", 422
        )
        require(
            re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", row["value"]) is not None,
            "invalid_provider_result",
            422,
        )


def extract(snapshot: Snapshot, row: dict[str, Any]) -> tuple[Fact | None, str | None]:
    """只使用带真实发布时间的当前受控网页，用户消息和记忆不能充当前值。"""
    source = snapshot.sources[int(row["source_id"][1:]) - 1]
    quote = row["quote"]
    try:
        parsed = urlsplit(source.url or "")
        valid_url = (
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.port in {None, 443}
            and parsed.username is None
        )
    except ValueError:
        valid_url = False
    if source.ref.kind != "web" or not valid_url:
        return None, "web_evidence_required"
    if quote not in source.content or any(
        row[k] not in quote for k in ("subject", "metric", "period", "unit", "value")
    ):
        return None, "quote_not_located"
    if re.search(r"(?<![0-9.+-])" + re.escape(row["value"]) + r"(?![0-9.])", quote) is None:
        return None, "quote_not_located"
    if not any(term in normalized(quote) for term in terms(snapshot.watch_topics)):
        return None, "outside_watch_scope"
    host = parsed.hostname
    if not host:
        return None, "web_evidence_required"
    return Fact(
        **{k: row[k] for k in ("subject", "metric", "period", "unit", "value", "source_id", "quote")},
        publisher=host.casefold(),
        observed_at=source.observed_at.isoformat(),
    ), None


def compare(previous: Fact, current: Fact) -> str:
    """发布时间严格前进才更新；同时间不同值视为冲突，抓取时间从不参与。"""
    require(previous.key == current.key, "invalid_baseline", 422)
    old, new = datetime.fromisoformat(previous.observed_at), datetime.fromisoformat(current.observed_at)
    if new < old:
        return "older_observation"
    if new == old:
        return "fact_unchanged" if previous.number == current.number else "conflicting_observation"
    return "fact_unchanged" if previous.number == current.number else "fact_changed"
