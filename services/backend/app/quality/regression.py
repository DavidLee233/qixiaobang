"""同套件逐项回归。基线必须是完整的离线报告，不能拿另一批或另一口径的高分混比。"""

from typing import Any

from .contracts import V2
from .report import Item, summarize


def _validate(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Item]:
    for key in (
        "schema_version",
        "suite_version",
        "suite_sha256",
        "assessment",
        "evidence",
        "ranking_source",
        "semantic_quality_verified",
    ):
        if (
            key not in baseline
            or type(baseline[key]) is not type(current[key])
            or baseline[key] != current[key]
        ):
            raise ValueError("incompatible baseline")
    items = baseline.get("items")
    if not isinstance(items, list) or len(items) != len(current["items"]):
        raise ValueError("incomplete baseline")
    indexed = {row.case_id: row for row in (Item.model_validate(item) for item in items)}
    ordered = []
    for row in current["items"]:
        prior = indexed.get(row["case_id"])
        if (
            prior is None
            or prior.group != row["group"]
            or prior.capability != row["capability"]
            or prior.expected_behavior != row["expected_behavior"]
            or prior.monitors_change != row["monitors_change"]
            or prior.measures.required != row["measures"]["required"]
            or (prior.status == "failed") != bool(prior.failures)
        ):
            raise ValueError("inconsistent baseline item")
        ordered.append(prior)
    summary = summarize(ordered)
    if current["suite_version"] != V2:
        summary["metrics"] = {}
    if any(baseline.get(k) != v for k, v in summary.items()):
        raise ValueError("inconsistent baseline totals")
    return indexed


def compare(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    """通过变失败、已有失败新增问题、提交变缺失都单独列出；修复不能抵消新问题。"""
    prior = _validate(current, baseline)
    regressed = []
    fixed = []
    newly_missing = []
    changed_failures: dict[str, dict[str, list[str]]] = {}
    for row in current["items"]:
        key = row["case_id"]
        before = prior[key]
        after = row["status"]
        added = set(row["failures"]) - set(before.failures)
        removed = set(before.failures) - set(row["failures"])
        # 即便两个版本都未通过，错字增多或找回的目标变少仍是逐案例退步。
        new_m = row["measures"]
        old_m = before.measures
        worse = (
            new_m["supported"] < old_m.supported
            or (new_m["retrieved_hits"] or 0) < (old_m.retrieved_hits or 0)
            or (new_m["ranked_hits"] or 0) < (old_m.ranked_hits or 0)
            or (new_m["first_rank"] or 4) > (old_m.first_rank or 4)
            or (old_m.edits is not None and (new_m["edits"] is None or new_m["edits"] > old_m.edits))
        )
        if before.status != "missing" and (after == "missing" or added or worse):
            regressed.append(key)
        if before.status != "missing" and after == "missing":
            newly_missing.append(key)
        if before.status != "passed" and after == "passed":
            fixed.append(key)
        if (added or removed) and "missing" not in (before.status, after):
            changed_failures[key] = {"added": sorted(added), "removed": sorted(removed)}
    # 分母不同（例如局部缺答）的测量不直接相减，避免把减少覆盖误报为质量提升。
    deltas = {}
    for name, new in current["metrics"].items():
        old = baseline["metrics"][name]
        deltas[name] = (
            round(new["value"] - old["value"], 6)
            if new["denominator"] and new["denominator"] == old["denominator"]
            else None
        )
    return {
        "regressed": regressed,
        "fixed": fixed,
        "newly_missing": newly_missing,
        "changed_failures": changed_failures,
        "metric_deltas": deltas,
        "passed_delta": current["counts"]["passed"] - baseline["counts"]["passed"],
    }
