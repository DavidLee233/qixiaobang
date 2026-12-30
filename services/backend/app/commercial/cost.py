"""商用验收的只读成本关卡。输入为同一 UTC 预留日的脱敏切片，不接数据库或供应商。

用持久阶段的冻结费率独立推导应有流水，再与实际 usage 账本逐笔核对。只接受完整
闭账样本；失败不产出看似完整的部分均值，也不修改余额、释放未知预留或代替人工结案。
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from app.modules.chat.policy import points_for as chat_points
from app.modules.task_usage.policy import points_for as task_points

# 同是 token 也不能借用另一个日池。按次重排的 request 不含搜索、网页或 OCR 许可。
_FIELDS = {
    "chat_token": ("input_tokens", "output_tokens"),
    "task_token": ("input_tokens", "output_tokens"),
    "audio_ms": ("audio_ms",),
    "request": ("request_count",),
}
_KINDS = ("search", "web", "document", "ocr")


class CostBlocked(ValueError):
    """阻断原因是固定短码，绝不拼入用户、业务标识、用量原文或供应商异常。"""


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise CostBlocked(code)


def _integer(value: object, minimum: int = 0, maximum: int = 10**12) -> int:
    # bool 是 int 的子类。拒绝布尔、浮点、数值字符串和缺失值，尤其不以零填未知费用。
    if type(value) is not int or not minimum <= value <= maximum:
        raise CostBlocked("invalid_integer")
    return value


@dataclass(frozen=True)
class Charge:
    """一次问答或阶段尝试。标识仅供切片内关联，不能按整个会议或报告合并取整。

    resolution 只能来自已核验的运营回执，not_sent 只表示已证明未许可发送的释放；
    不能根据未见正文猜测免费。用量按原单位提供，token 必须同时有输入和输出。
    """

    attempt: str
    budget_id: str
    pool: str
    reserved_units: int
    units_per_point: int
    reserved_points: int
    state: str
    settled_points: int | None
    usage: Mapping[str, int | None]
    max_output_tokens: int | None = None
    resolution: str | None = None


@dataclass(frozen=True)
class Entry:
    """commerce 流水中 source=usage 的最小投影，budget_id 取自 reference_id。"""

    budget_id: str
    kind: str
    amount: int


@dataclass(frozen=True)
class Permit:
    """出站许可唯一键与当时的估价。returned 仅表示已回执，不等于厂商收费成功。"""

    origin: str
    run_id: str
    kind: str
    step: int
    unit_cost_fen: int | None
    outcome: str


@dataclass(frozen=True)
class Sample:
    """一次已封口的 UTC 日切片。调用方负责鉴权、投影、同日筛选及完整性。

    point_limit 是本次验收的帮豆净消费上限，不替代真实账户的逐笔可用余额检查。
    external_limits 按能力提供 (日许可数, 日估算分)，不同能力不共享余额。
    """

    charges: tuple[Charge, ...]
    ledger: tuple[Entry, ...]
    permits: tuple[Permit, ...]
    unit_limits: Mapping[str, int]
    point_limit: int
    external_limits: Mapping[str, tuple[int, int]]


def _measure(row: Charge) -> tuple[int, int, int]:
    """返回原始技术用量、客户消费帮豆、经核实由平台承担的超额帮豆。"""
    _require(row.pool in _FIELDS, "unknown_pool")
    _require(row.state in ("settled", "released"), "unclosed_charge")
    price = _integer(row.units_per_point, 1, 10**9)
    points = chat_points if row.pool == "chat_token" else task_points
    held = _integer(row.reserved_points, 1)
    _require(held == points(_integer(row.reserved_units, 1), price), "invalid_hold")
    charged = _integer(row.settled_points)
    if row.resolution == "not_sent":
        _require(row.state == "released" and row.usage == {} and charged == 0, "invalid_release")
        return 0, 0, 0

    fields = _FIELDS[row.pool]
    _require(set(row.usage) == set(fields), "incomplete_usage")
    units = sum(_integer(row.usage[name]) for name in fields)
    over = units > row.reserved_units
    if "output_tokens" in fields:
        maximum = _integer(row.max_output_tokens, 0, 4096)
        over = over or _integer(row.usage["output_tokens"]) > maximum
    # 超出自动许可范围即需运营核对，即使取整后客户积分未变。只有明确的
    # settle_capped 回执可解释超额；技术日池始终记全量，不能截到用户预留。
    actual = points(units, price)
    if actual > held:
        _require(row.resolution == "settle_capped", "exceeds_hold")
    else:
        _require(row.resolution in (None, "settle", "release"), "invalid_resolution")
        _require(not over or row.resolution == "settle", "requires_review")
    if row.state == "released" or row.resolution == "release":
        _require(units == 0 and row.state == "released", "invalid_release")
    # 问答自动结算会把可靠的零 token 标为 settled。任务会计及人工结案则将零扣费
    # 记为 released；二者底层 usage 预算都只应有 reserve 和 release 两行。
    if units == 0 and (row.pool != "chat_token" or row.resolution is not None):
        _require(row.state == "released", "invalid_release")
    _require(charged == min(actual, held), "incorrect_charge")
    return units, charged, actual - charged


def _ledger(entries: tuple[Entry, ...]) -> dict[tuple[str, str], int]:
    """同键重放应只有一行。不同键再次消费同一预算，即便拆分后合计正确也拒绝。"""
    result: dict[tuple[str, str], int] = {}
    for entry in entries:
        key = entry.budget_id, entry.kind
        _require(key not in result, "duplicate_entry")
        result[key] = _integer(entry.amount, 1)
    return result


def _external(sample: Sample) -> dict[str, dict[str, int]]:
    """每项许可使用自身快照；未定价或在途、超时均阻断验收，绝不当成零元重算。"""
    stats: dict[str, dict[str, int]] = {}
    seen: set[tuple[str, str, str, int]] = set()
    for permit in sample.permits:
        kind = permit.kind
        _require(kind in _KINDS and kind in sample.external_limits, "missing_external_limit")
        _require(bool(permit.run_id.strip()), "missing_id")
        if kind == "ocr":
            _require(permit.origin == "ocr", "invalid_origin")
            _integer(permit.step, 1, 96)
        else:
            _require(permit.origin in ("decision", "intelligence"), "invalid_origin")
            _integer(permit.step, 0, 12)
        key = permit.origin, permit.run_id, kind, permit.step
        _require(key not in seen, "duplicate_permit")
        seen.add(key)
        _require(permit.outcome == "returned", "unresolved_permit")
        _require(permit.unit_cost_fen is not None, "unpriced_permit")
        totals = stats.setdefault(kind, {"calls": 0, "estimated_cny_fen": 0})
        totals["calls"] += 1
        totals["estimated_cny_fen"] += _integer(permit.unit_cost_fen, 0, 10**6)
        calls, fen = sample.external_limits[kind]
        _require(totals["calls"] <= _integer(calls, 1, 100_000), "call_limit")
        _require(totals["estimated_cny_fen"] <= _integer(fen, 0, 10**9), "fen_limit")
    return stats


def audit_cost(sample: Sample) -> dict[str, Any]:
    """核对一个完整样本并返回白名单聚合；任何一项异常均抛出 CostBlocked。

    账本按预算核销而非总额抵销。过往已释放的预留可供后续尝试使用，因此不将
    历史预留总和当作日消费。技术限额按原日累计可靠实际用量，不把不同单位相加。
    """
    _require(bool(sample.charges or sample.permits), "empty_sample")
    _require(all(pool in _FIELDS for pool in sample.unit_limits), "unknown_pool")
    _require(all(kind in _KINDS for kind in sample.external_limits), "unknown_kind")
    cap = _integer(sample.point_limit, 0, 2**60)
    pools: dict[str, dict[str, int]] = {}
    attempts: set[str] = set()
    expected: dict[tuple[str, str], int] = {}
    consumed = absorbed = released = 0
    for row in sample.charges:
        _require(bool(row.attempt.strip() and row.budget_id.strip()), "missing_id")
        _require(row.attempt not in attempts, "duplicate_attempt")
        attempts.add(row.attempt)
        _require((row.budget_id, "reserve") not in expected, "duplicate_budget")
        units, charged, excess = _measure(row)
        _require(row.pool in sample.unit_limits, "missing_unit_limit")
        limit = _integer(sample.unit_limits[row.pool], 1)
        totals = pools.setdefault(row.pool, {"attempts": 0, "metered": 0, "units": 0, "points": 0})
        totals["attempts"] += 1
        totals["metered"] += int(row.resolution != "not_sent")
        totals["units"] += units
        totals["points"] += charged
        _require(row.reserved_units <= limit and totals["units"] <= limit, "unit_limit")
        consumed += charged
        absorbed += excess
        _require(consumed <= cap, "point_limit")
        expected[row.budget_id, "reserve"] = row.reserved_points
        if charged:
            expected[row.budget_id, "consume"] = charged
        remainder = row.reserved_points - charged
        if remainder:
            expected[row.budget_id, "release"] = remainder
            released += remainder
    _require(_ledger(sample.ledger) == expected, "ledger_mismatch")
    return {
        "attempts": len(attempts),
        "consumed_points": consumed,
        "released_points": released,
        "absorbed_points": absorbed,
        "pools": pools,
        "external": _external(sample),
    }


def evaluate() -> dict[str, Any]:
    """总 CLI 的确定性自检。预期拒绝必须命中指定原因；意外放行、错因或错算均失败。

    固定正例的流水独立手填，不由被测算法生成。负例只计入拒绝测试分母，
    不能混入成本样本。每次重新构造，不读取环境、外部配置、账户或厂商凭据。
    """
    chat = Charge(
        "a", "1", "chat_token", 300, 100, 3, "settled", 2, {"input_tokens": 100, "output_tokens": 1}, 64
    )
    report = Charge(
        "b", "2", "task_token", 100, 100, 1, "settled", 1, {"input_tokens": 90, "output_tokens": 10}, 32
    )
    audio = Charge("c", "3", "audio_ms", 60000, 30000, 2, "settled", 2, {"audio_ms": 30001})
    rank = Charge("d", "4", "request", 1, 1, 1, "settled", 1, {"request_count": 1})
    stopped = Charge("e", "5", "task_token", 100, 100, 1, "released", 0, {}, 32, "not_sent")
    first = Permit("decision", "x", "search", 0, 3, "returned")
    second = Permit("intelligence", "y", "search", 0, 4, "returned")
    ledger = (
        Entry("1", "reserve", 3),
        Entry("1", "consume", 2),
        Entry("1", "release", 1),
        Entry("2", "reserve", 1),
        Entry("2", "consume", 1),
        Entry("3", "reserve", 2),
        Entry("3", "consume", 2),
        Entry("4", "reserve", 1),
        Entry("4", "consume", 1),
        Entry("5", "reserve", 1),
        Entry("5", "release", 1),
    )
    limits = {"chat_token": 300, "task_token": 200, "audio_ms": 60000, "request": 1}
    sample = Sample(
        (chat, report, audio, rank, stopped), ledger, (first, second), limits, 6, {"search": (2, 7)}
    )

    def change(**fields: Any) -> Sample:
        return replace(sample, charges=(replace(chat, **fields), *sample.charges[1:]))

    # 正例二使用独立的运营结案快照，客户仍只付预留上限，超额不从日池抹掉。
    capped = replace(
        sample,
        charges=(replace(rank, usage={"request_count": 2}, resolution="settle_capped"),),
        ledger=(Entry("4", "reserve", 1), Entry("4", "consume", 1)),
        permits=(),
        unit_limits={"request": 2},
    )
    denials = (
        ("empty_sample", replace(sample, charges=(), ledger=(), permits=())),
        ("duplicate_entry", replace(sample, ledger=(*ledger, ledger[1]))),
        ("ledger_mismatch", replace(sample, ledger=ledger[:-1])),
        ("duplicate_attempt", replace(sample, charges=(*sample.charges, chat))),
        ("duplicate_budget", replace(sample, charges=(*sample.charges, replace(chat, attempt="another")))),
        ("unclosed_charge", change(state="review", settled_points=None)),
        ("incomplete_usage", change(usage={"input_tokens": 100})),
        ("invalid_integer", change(usage={"input_tokens": 100, "output_tokens": None})),
        ("invalid_integer", change(units_per_point=0)),
        ("incorrect_charge", change(settled_points=1)),
        ("requires_review", change(max_output_tokens=0)),
        ("exceeds_hold", change(usage={"input_tokens": 300, "output_tokens": 1})),
        ("point_limit", replace(sample, point_limit=5)),
        ("unit_limit", replace(capped, unit_limits={"request": 1})),
        ("missing_unit_limit", replace(sample, unit_limits={"chat_token": 300})),
        ("call_limit", replace(sample, external_limits={"search": (1, 7)})),
        ("fen_limit", replace(sample, external_limits={"search": (2, 6)})),
        ("duplicate_permit", replace(sample, permits=(first, first))),
        ("unresolved_permit", replace(sample, permits=(replace(first, outcome="uncertain"),))),
        ("unpriced_permit", replace(sample, permits=(replace(first, unit_cost_fen=None),))),
    )
    # 整体比对手算结果，既检查单位归类与分母，也防止额外字段（例如关联编号）
    # 进入总报告。运营超额样本独立返回，不与正常基准重复统计。
    baseline = {
        "attempts": 5,
        "consumed_points": 6,
        "released_points": 2,
        "absorbed_points": 0,
        "pools": {
            "chat_token": {"attempts": 1, "metered": 1, "units": 101, "points": 2},
            "task_token": {"attempts": 2, "metered": 1, "units": 100, "points": 1},
            "audio_ms": {"attempts": 1, "metered": 1, "units": 30001, "points": 2},
            "request": {"attempts": 1, "metered": 1, "units": 1, "points": 1},
        },
        "external": {"search": {"calls": 2, "estimated_cny_fen": 7}},
    }
    reconciled = {
        "attempts": 1,
        "consumed_points": 1,
        "released_points": 0,
        "absorbed_points": 1,
        "pools": {"request": {"attempts": 1, "metered": 1, "units": 2, "points": 1}},
        "external": {},
    }
    positives = (("baseline", sample, baseline), ("reconciled", capped, reconciled))
    metrics: dict[str, Any] = {}
    refused = 0
    for name, case, expected in positives:
        try:
            result = audit_cost(case)
        except CostBlocked:
            continue
        if result == expected:
            metrics[name] = result
    for code, case in denials:
        try:
            audit_cost(case)
        except CostBlocked as error:
            refused += int(str(error) == code)
    total = len(positives) + len(denials)
    failed = total - len(metrics) - refused
    metrics.update(positive_cases=len(positives), negative_cases=len(denials), expected_rejections=refused)
    return {"passed": failed == 0, "total": total, "failed": failed, "metrics": metrics}
