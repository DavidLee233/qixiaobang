"""脱敏的逐案例结果与分母。分数统一为 [0,1] 比例；字符错误率可因插入超过 1。"""

from collections import Counter
from typing import Any, Literal

from .contracts import Behavior, Case, Result, Strict
from .metrics import Failure, Measurements, score


class Item(Strict):
    case_id: str
    capability: str
    group: str
    expected_behavior: Behavior
    monitors_change: bool
    status: Literal["missing", "failed", "passed"]
    failures: list[Failure]
    requires_human_review: Literal[True] = True
    first_content_ms: int | None
    input_tokens: int | None
    output_tokens: int | None
    measures: Measurements


def check_case(case: Case, result: Result | None) -> Item:
    failures, m = score(case, result)
    return Item(
        case_id=case.id,
        capability=case.capability,
        group=case.group or "legacy",
        expected_behavior=case.behavior,
        monitors_change=case.change is not None,
        status="missing" if result is None else "failed" if failures else "passed",
        failures=failures,
        measures=m,
        first_content_ms=result.first_content_ms if result else None,
        input_tokens=result.input_tokens if result else None,
        output_tokens=result.output_tokens if result else None,
    )


def _counts(rows: list[Item]) -> dict[str, int]:
    return {status: sum(row.status == status for row in rows) for status in ("passed", "failed", "missing")}


def _ratio(n: int | float, d: int) -> dict[str, int | float | None]:
    return {"numerator": n, "denominator": d, "value": round(n / d, 6) if d else None}


def _breakdown(rows: list[Item], field: str) -> dict[str, Any]:
    buckets: dict[str, list[Item]] = {}
    for row in rows:
        buckets.setdefault(getattr(row, field), []).append(row)
    return {
        name: {"counts": _counts(items), "score": _ratio(_counts(items)["passed"], len(items))}
        for name, items in buckets.items()
    }


def summarize(rows: list[Item]) -> dict[str, Any]:
    """按固定案例数计总分，缺失不缩小分母。各测量额外公开覆盖数，缺实测不作零误差。"""
    counts = _counts(rows)
    ranking = [row.measures for row in rows if row.group == "ranking"]
    targets = sum(m.required for m in ranking)
    asr = [row.measures for row in rows if row.group == "transcription"]
    supported = sum(row.measures.supported for row in rows if row.measures.required)
    changes = [row for row in rows if row.monitors_change]
    return {
        "counts": counts,
        "score": _ratio(counts["passed"], len(rows)),
        "coverage": _ratio(len(rows) - counts["missing"], len(rows)),
        "by_capability": _breakdown(rows, "capability"),
        "by_group": _breakdown(rows, "group"),
        "by_expected_behavior": _breakdown(rows, "expected_behavior"),
        "failure_counts": dict(sorted(Counter(reason for row in rows for reason in row.failures).items())),
        "metrics": {
            "behavior_accuracy": _ratio(
                sum(row.status != "missing" and "behavior_mismatch" not in row.failures for row in rows),
                len(rows),
            ),
            "change_accuracy": _ratio(
                sum(row.status != "missing" and "change_mismatch" not in row.failures for row in changes),
                len(changes),
            ),
            "location_precision": _ratio(supported, sum(row.measures.cited for row in rows)),
            "location_recall": _ratio(supported, sum(row.measures.required for row in rows)),
            "ranking_coverage": _ratio(sum(m.ranked_hits is not None for m in ranking), len(ranking)),
            "recall_at_3": _ratio(sum(m.retrieved_hits or 0 for m in ranking), targets),
            "reranked_recall_at_3": _ratio(sum(m.ranked_hits or 0 for m in ranking), targets),
            "mrr_at_3": _ratio(sum(1 / m.first_rank for m in ranking if m.first_rank), len(ranking)),
            "transcript_coverage": _ratio(sum(m.characters is not None for m in asr), len(asr)),
            "character_error_rate": _ratio(
                sum(m.edits or 0 for m in asr), sum(m.characters or 0 for m in asr)
            ),
        },
    }
