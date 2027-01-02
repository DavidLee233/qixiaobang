"""第三阶段离线验收规则。只接收合成评测摘要和测试生命周期，不依赖数据库或运行时身份。"""

from collections import Counter
import json
from typing import Any

# 用固定清单而非自动发现：缺文件、空收集或单项被跳过时，不允许其他项的成功抵消。
FILES = {
    "permissions": {"tests/commercial/test_permissions.py": 18, "tests/dashboard/test_http.py": 7},
    "cost": {
        "tests/commercial/test_cost.py": 17,
        "tests/evidence_admin/test_budget_runtime.py": 9,
        "tests/task_usage/test_accounting.py": 23,
        "tests/semantic_memory/test_late_completion.py": 6,
        "tests/chat/test_usage_review.py": 9,
        "tests/commerce/test_partial_refunds_independent.py": 51,
    },
    "value": {
        "tests/commercial/test_value.py": 13,
        "tests/commercial/test_pilot.py": 1,
        "tests/dashboard/test_workflow.py": 7,
        "tests/metrics/test_http_workflow.py": 9,
    },
    "quality": {
        "tests/commercial/test_quality.py": 20,
        "tests/quality/test_acceptance.py": 7,
        "tests/quality/test_local_baseline.py": 7,
    },
}
EVALUATORS = {"cost": 22, "value": 14, "quality": 72}


def checked_summary(result: object) -> dict[str, Any]:
    """严格校验分母与类型，拒绝 True 冒充 1、空集通过、非有限数和异常时的缺省成功。"""
    invalid = {"passed": False, "error": "invalid_summary"}
    if not isinstance(result, dict):
        return invalid
    passed, total, failed, metrics = (result.get(k) for k in ("passed", "total", "failed", "metrics"))
    if (
        type(passed) is not bool
        or type(total) is not int
        or type(failed) is not int
        or total <= 0
        or not 0 <= failed <= total
        or not isinstance(metrics, dict)
        or not metrics
    ):
        return invalid
    try:
        json.dumps(metrics, allow_nan=False)
    except (TypeError, ValueError):
        return invalid
    return {"passed": passed and failed == 0, "total": total, "failed": failed, "metrics": metrics}


def evidence(
    cases: dict[str, list[tuple[str, str]]], results: dict[str, Any], exit_code: int, incomplete: bool
) -> dict[str, Any]:
    """每个测试只计一次。拆卸失败仍是失败；跳过、预期失败、缺失回执均不能贡献通过数。

    权限项只用 HTTP 回归作为证据，不重复给权限模拟打分。其余三项还需各自的离线评测。
    不持久化参数化用例名、断言原文、请求或错误栈。只报告失败所属文件。
    """
    expected = [("setup", "passed"), ("call", "passed"), ("teardown", "passed")]
    counts: dict[str, Counter[str]] = {path: Counter() for paths in FILES.values() for path in paths}
    for node, phases in cases.items():
        path = node.partition("::")[0].replace(chr(92), "/")
        if path not in counts:
            incomplete = True
            continue
        outcomes = {outcome for _, outcome in phases}
        state = "passed" if phases == expected else "incomplete"
        if "failed" in outcomes:
            state = "failed"
        elif "skipped" in outcomes:
            state = "skipped"
        counts[path][state] += 1

    axes = {}
    for axis, paths in FILES.items():
        numbers = sum((counts[path] for path in paths), Counter())
        blocked = [
            path
            for path, minimum in paths.items()
            if counts[path]["passed"] < minimum or counts[path].total() != counts[path]["passed"]
        ]
        summary = checked_summary(results.get(axis)) if axis in EVALUATORS else None
        axes[axis] = {
            "passed": not blocked
            and (summary is None or (summary["passed"] and summary["total"] >= EVALUATORS[axis])),
            "tests": {key: numbers[key] for key in ("passed", "failed", "skipped", "incomplete")},
            "files": {path: counts[path].total() for path in paths},
            "blocked_files": blocked,
            "evaluation": summary,
        }
    return {
        "passed": exit_code == 0 and not incomplete and all(row["passed"] for row in axes.values()),
        "pytest_exit": exit_code,
        "collection_incomplete": incomplete,
        "axes": axes,
    }
