"""对齐离线结果，生成可复算的规则评测。没有数据库、模型调用或人工验收副作用。"""

from hashlib import sha256
import json
from typing import Any

from .contracts import Case as Case, Result as Result, Suite as Suite, V2
from .report import check_case, summarize


def export_inputs(suite: Suite) -> list[dict[str, Any]]:
    """本地离线作答材料采用字段允许列表，禁止把事实结论、要求词和标准位置泄露给被测端。

    仅供合成文本演练，输入包含权限状态、诱导片段和模拟转写，绝不可视作外发授权。
    """
    if suite.version != V2:
        raise ValueError("only the synthetic v2 suite has separate inputs")
    return [
        {
            "case_id": case.id,
            "capability": case.capability,
            "prompt": case.prompt,
            "subject": case.labels.subject,
            "sources": case.labels.sources,
        }
        for case in suite.cases
        if case.labels is not None
    ]


def evaluate(suite: Suite, results: list[Result], *, synthetic: bool) -> dict[str, Any]:
    """不按位置匹配、不回填答案。同名套件若改过标签，不能拿旧报告当基线。

    v2 案例来源固定为合成，调用者漏传标签也不能改成采集证据。保留 v1 原有入口。
    指纹仅用来检测规则/语料差异，不是对报告签名或证明其采集来源。
    """
    by_id = {result.case_id: result for result in results}
    identifiers = {case.id for case in suite.cases}
    if len(by_id) != len(results) or not set(by_id) <= identifiers:
        raise ValueError("duplicate or unknown result identifiers")
    rows = [check_case(case, by_id.get(case.id)) for case in suite.cases]
    canonical = json.dumps(suite.model_dump(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    summary = summarize(rows)
    if suite.version != V2:
        # 旧集只有白名单，没有精确相关位置；不能跨口径给出精确率。
        summary["metrics"] = {}
    return {
        "schema_version": "offline-rules.v2",
        "suite_version": suite.version,
        "suite_sha256": sha256(canonical.encode()).hexdigest(),
        "ranking_source": "provided",
        "evidence": "synthetic" if synthetic or suite.version == V2 else "collected",
        "assessment": "deterministic_rules_only",
        "semantic_quality_verified": False,
        **summary,
        "items": [row.model_dump() for row in rows],
    }
