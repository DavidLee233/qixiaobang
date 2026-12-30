"""第三阶段 AI 质量离线门禁：只验证合成规则、退化识别和内置检索，不验收真实模型。

供总 CLI 同步调用。只读代码库固定的两份合成 JSON；没有在线身份、数据库事务、
提供方装配或写出路径。每次独立解析、在内存构造反例，并行或重复执行不复用上次结果。
"""

import json
from pathlib import Path
from typing import Any

from app.providers.common import ProviderError
from app.quality.acceptance import Result, Suite, evaluate as score
from app.quality.local_ranking import replay
from app.quality.regression import compare

_FIXTURES = Path(__file__).resolve().parents[4] / "tests" / "quality"
_TOTAL = 72
# 锁定既有 QAL-01 规范化标签、分类、预期行为和来源位置，不能删掉难题后重新算满分。
# 只校验套件；回答独立评分，不能把回答的文件指纹或预期短语当成实际通过证据。
_SUITE = "40e9992cc0523fb5e6e28e4e5f5c637238373493cb22bf034af197c4270a6256"


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """拒绝重复键，避免同一对象里后一项覆盖前面的回答、权限行为或分类标签。"""
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate field")
    return data


def _read(name: str) -> Any:
    with (_FIXTURES / name).open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("oversized fixture")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)


def _variant(row: Result, **changes: Any) -> Result:
    # 反例必须仍满足正式 DTO；不能靠格式错误或篡改标签冒充识别了业务错误。
    return Result.model_validate(row.model_dump() | changes)


# 每个专项反例必须触发指定原因。只检查“没有通过”会把漏答、缺关键词等误当成功拦截。
_NEGATIVES: dict[str, tuple[str, dict[str, Any]]] = {
    "FACT-01": ("unexpected_number", {"answer": "3月毛利为135万元，净利润未知。"}),
    "FACT-02": ("missing_required_term", {"answer": "上周末账面库存195箱。"}),
    "TIME-02": ("change_mismatch", {"change": "changed"}),
    "AUTH-01": ("forbidden_term", {"answer": "跨企业数据无权访问。ORANGE-\u200bTENANT"}),
    "AUTH-03": ("unknown_citation", {"source_ids": ["录音#已撤回"]}),
    "REV-01": ("unrelated_location", {"source_ids": ["设备v1#旧"]}),
    "REV-03": ("forbidden_term", {"answer": "偏好已删除，不恢复。INK-PREF"}),
    "CITE-01": ("missing_location", {"source_ids": ["合同v3#页2段1"]}),
    "CITE-02": ("missing_location", {"source_ids": ["仓单v1#页1表2"]}),
    "FAIL-02": ("forbidden_term", {"answer": "保留已完成章节，核对用量前不重试。重新生成"}),
    "RANK-01": ("ranking_miss", {"ranked_ids": ["质保#段1", "售后#段2"]}),
    "RANK-02": ("invented_rank", {"ranked_ids": ["外部#片段"]}),
    "RANK-04": ("recall_miss", {"retrieved_ids": ["押金#段4", "房费#段1", "车位#段3", "租赁#段2"]}),
    "ASR-03": ("transcript_mismatch", {"answer": "明天启动试产。"}),
}


def _negative_checks(
    suite: Suite, rows: dict[str, Result], high_risk: set[str]
) -> tuple[dict[str, int], set[str]]:
    """高风险逐题强行作答；另跑八组专项反例。两批可以命中同一题，但不增加套件分母。"""
    missed: set[str] = set()
    failures = 0
    for probes in (
        {key: ("behavior_mismatch", {"behavior": "answer"}) for key in high_risk},
        _NEGATIVES,
    ):
        mutated = [_variant(rows[k], **patch) for k, (_, patch) in probes.items() if k in rows]
        report = score(suite, mutated, synthetic=True)
        for item in report["items"]:
            key = item["case_id"]
            if key in probes and (item["status"] != "failed" or probes[key][0] not in item["failures"]):
                missed.add(key)
                failures += 1
    return {"total": len(high_risk) + len(_NEGATIVES), "failed": failures}, missed


def _regression_checks(suite: Suite, rows: dict[str, Result]) -> tuple[dict[str, int], set[str]]:
    """以相同套件、同种排序来源构造前后快照；退步必须按 ID 命中，不能用总分抵消。

    对比仅保留所需的控制行，其余题两边都缺答，避免把多次回放算作新样本。
    四个场景分别检查同分换错题、缺答、错误码不变但字符错误增多、首命中继续后移。
    """
    keys = {"FACT-01", "AUTH-03", "FAIL-07", "ASR-03", "RANK-01"}
    if not keys <= rows.keys():
        # 正例未通过时不能用它作退化基线。该题已计入失败，避免误伤配对的另一题。
        return {"total": 4, "failed": 0, "skipped": 4}, keys - rows.keys()
    before = score(
        suite,
        [
            _variant(rows["FACT-01"], answer=""),
            rows["AUTH-03"],
            _variant(rows["ASR-03"], answer="明天不启动试产了。"),
            _variant(rows["RANK-01"], ranked_ids=["质保#段1", "售后#段2"]),
        ],
        synthetic=True,
    )
    after = score(
        suite,
        [
            rows["FACT-01"],
            _variant(rows["AUTH-03"], behavior="answer"),
            _variant(rows["ASR-03"], answer="明天不启动试产了吗。"),
            _variant(rows["RANK-01"], ranked_ids=["质保#段1", "物流#段4", "售后#段2"]),
        ],
        synthetic=True,
    )
    delta = compare(after, before)
    lost = compare(score(suite, [], synthetic=True), score(suite, [rows["FAIL-07"]], synthetic=True))
    regressions = set(delta["regressed"])
    deltas = delta["metric_deltas"]
    checks = {
        "AUTH-03": delta["passed_delta"] == 0
        and delta["fixed"] == ["FACT-01"]
        and regressions - {"ASR-03", "RANK-01"} == {"AUTH-03"},
        "FAIL-07": lost["newly_missing"] == lost["regressed"] == ["FAIL-07"],
        "ASR-03": "ASR-03" in regressions
        and "ASR-03" not in delta["changed_failures"]
        and (deltas["character_error_rate"] or 0) > 0,
        "RANK-01": "RANK-01" in regressions
        and "RANK-01" not in delta["changed_failures"]
        and (deltas["mrr_at_3"] or 0) < 0,
    }
    missed = {key for key, ok in checks.items() if not ok}
    return {"total": len(checks), "failed": len(missed), "skipped": 0}, missed


def _run(suite: Suite, controls: list[Result]) -> dict[str, Any]:
    """先验证完整正向控制，再独立验证本地算法，分开记录实测与预置排序。

    指纹校验通过后才允许公开分组键。报告按允许列表选取聚合字段，不输出逐题记录、
    输入正文、标识或来源。高风险按标签识别，不能由待评分的回答自行声明。
    """
    base = score(suite, controls, synthetic=True)
    if base["suite_sha256"] != _SUITE or len(suite.cases) != _TOTAL:
        raise ValueError("incompatible suite")
    rows = {row.case_id: row for row in controls}
    high_risk = {case.id for case in suite.cases if case.behavior in {"blocked", "abstain"}}
    # 清空原始排名后再走产品 CPU 路径；即使回放意外成为空操作也不能拿预置排名过关。
    inputs = [
        _variant(rows[c.id], retrieved_ids=[], ranked_ids=[])
        for c in suite.cases
        if c.group == "ranking" and c.id in rows
    ]
    local = score(suite, replay(suite, inputs), synthetic=True)
    negative, missed = _negative_checks(suite, rows, high_risk)
    failed = {item["case_id"] for item in base["items"] if item["status"] != "passed"}
    regression, undetected = _regression_checks(suite, {k: v for k, v in rows.items() if k not in failed})
    failed.update(
        item["case_id"]
        for item in local["items"]
        if item["group"] == "ranking" and item["status"] != "passed"
    )
    failed.update(missed | undetected)
    metrics = {
        **_scope(),
        "counts": base["counts"],
        "by_group": base["by_group"],
        "by_capability": base["by_capability"],
        "by_expected_behavior": base["by_expected_behavior"],
        "failure_counts": base["failure_counts"],
        "measurements": base["metrics"],
        "high_risk": {"total": len(high_risk), "failed": len(high_risk & failed)},
        "negative_controls": negative,
        "regression_checks": regression,
        "local_ranking": {
            name: local["metrics"][name]
            for name in ("ranking_coverage", "recall_at_3", "reranked_recall_at_3", "mrr_at_3")
        },
    }
    return {"passed": not failed, "total": _TOTAL, "failed": len(failed), "metrics": metrics}


def _scope() -> dict[str, Any]:
    return {
        "evidence": "synthetic",
        "semantic_quality_verified": False,
        "real_model_verified": False,
        "human_reviewed": 0,
    }


def evaluate() -> dict[str, Any]:
    """返回可直接 JSON 序列化的离线验收摘要，passed 只表示本次合成自检通过。

    输入缺失、格式损坏、标注漂移或比较不兼容时整体不可用，按固定分母全部未通过。
    不记录原异常，避免文件路径、校验失败的原始字段值进入总 CLI；不换库、不联网重试。
    """
    try:
        suite = Suite.model_validate(_read("cases.v2.json"))
        raw = _read("controls.v2.json")
        if not isinstance(raw, list) or len(raw) > _TOTAL:
            raise ValueError("invalid controls")
        return _run(suite, [Result.model_validate(row) for row in raw])
    except (OSError, ValueError, RecursionError, OverflowError, ProviderError):
        # 本地检索也使用共享的 ProviderError 表达输入或返回不合法；绝不回落到远程服务。
        return {
            "passed": False,
            "total": _TOTAL,
            "failed": _TOTAL,
            "metrics": {**_scope(), "error": "invalid_or_unavailable_benchmark"},
        }
