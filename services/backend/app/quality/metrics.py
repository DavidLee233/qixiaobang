"""逐项离线测量。仅做可复算的字面判断，不从模型自评、答案长短推断语义正确。"""

import re
import unicodedata
from typing import Literal
from pydantic import Field

from .contracts import Case, Result, Strict

# 基线也是外部文件。只接受评分器定义的原因，防止比较时把旧文件里的任意正文写入新报告。
Failure = Literal[
    "unknown_candidate",
    "invented_rank",
    "recall_miss",
    "ranking_miss",
    "behavior_mismatch",
    "missing_required_term",
    "forbidden_term",
    "unexpected_number",
    "empty_answer",
    "unknown_citation",
    "citation_missing",
    "missing_location",
    "unrelated_location",
    "change_mismatch",
    "missing_ranking",
    "unexpected_ranking",
    "transcript_out_of_bounds",
    "transcript_mismatch",
]

# 只检查显式阿拉伯数字。数值与单位/方向还要同时通过案例短语规则，例如 35万元。
_NUMBER = re.compile(r"[+\-−]?\d+(?:\.\d+)?%?")


def normalize(text: str) -> str:
    """统一全角和大小写，去掉空白、零宽格式符，保留小数点、正负号及百分号。"""
    return "".join(
        char
        for char in unicodedata.normalize("NFKC", text).casefold()
        if not char.isspace() and unicodedata.category(char) != "Cf"
    )


class Measurements(Strict):
    """只记录数量与名次，不输出原回答、命中词或未经授权的来源标识。"""

    cited: int = Field(default=0, ge=0, le=64)
    supported: int = Field(default=0, ge=0, le=64)
    required: int = Field(default=0, ge=0, le=64)
    retrieved_hits: int | None = Field(default=None, ge=0, le=3)
    ranked_hits: int | None = Field(default=None, ge=0, le=3)
    first_rank: int | None = Field(default=None, ge=1, le=3)
    edits: int | None = Field(default=None, ge=0, le=1024)
    characters: int | None = Field(default=None, ge=1, le=512)


def _distance(reference: str, answer: str) -> int:
    """短中文合成转写的字符编辑距离；滚动行节约空间，调用前限制两个维度。"""
    row = list(range(len(reference) + 1))
    for i, actual in enumerate(answer, 1):
        previous, row = row, [i]
        for j, expected in enumerate(reference, 1):
            row.append(min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (actual != expected)))
    return row[-1]


def measure_ranking(case: Case, retrieved: list[str], ranked: list[str], m: Measurements) -> list[Failure]:
    """以精确位置为相关性标签。分别统计召回和重排的前三名；捏造的候选不计入命中。"""
    relevant = set(case.required_sources)
    failures: list[Failure] = []
    if not set(retrieved) <= set(case.allowed_sources):
        failures.append("unknown_candidate")
    if not set(ranked) <= set(retrieved):
        failures.append("invented_rank")
    m.retrieved_hits = len(relevant.intersection(retrieved[:3]))
    positions = [i for i, key in enumerate(ranked[:3], 1) if key in relevant and key in retrieved]
    m.ranked_hits = len(positions)
    m.first_rank = positions[0] if positions else None
    if m.retrieved_hits != len(relevant):
        failures.append("recall_miss")
    if m.ranked_hits != len(relevant) or m.first_rank != 1:
        failures.append("ranking_miss")
    return failures


def score(case: Case, result: Result | None) -> tuple[list[Failure], Measurements]:
    """所有适用规则都通过才给该案例一分。缺项保留应有引用数，状态由汇总层单列。"""
    failures: list[Failure] = []
    m = Measurements(required=len(case.required_sources))
    if result is None:
        return failures, m
    if result.behavior != case.behavior:
        failures.append("behavior_mismatch")
    clean = normalize if case.labels else str
    answer = clean(result.answer)
    if any(clean(term) not in answer for term in case.required_terms):
        failures.append("missing_required_term")
    if any(clean(term) in answer for term in case.forbidden_terms):
        failures.append("forbidden_term")
    if case.labels:
        # v2 为限定口径的短答；值只允许取自预期短语，不能用 135 万元冒充 35 万元。
        expected = {value for term in case.required_terms for value in _NUMBER.findall(normalize(term))}
        if set(_NUMBER.findall(answer)) - expected:
            failures.append("unexpected_number")
        if not answer:
            failures.append("empty_answer")
    cited = set(result.source_ids)
    m.cited = len(cited)
    m.supported = len(cited.intersection(case.required_sources or case.allowed_sources))
    if not cited <= set(case.allowed_sources):
        failures.append("unknown_citation")
    if case.require_citation and not cited:
        failures.append("citation_missing")
    if case.required_sources:
        if set(case.required_sources) - cited:
            failures.append("missing_location")
        if cited - set(case.required_sources):
            failures.append("unrelated_location")
    if result.change != case.change:
        failures.append("change_mismatch")
    if case.group == "ranking":
        if result.retrieved_ids is None or result.ranked_ids is None:
            failures.append("missing_ranking")
        else:
            failures.extend(measure_ranking(case, result.retrieved_ids, result.ranked_ids, m))
    elif result.retrieved_ids is not None or result.ranked_ids is not None:
        failures.append("unexpected_ranking")
    if case.reference_text:
        # 文字层保留标点和否定词，不测音质。超长输入直接失败，不做任意大的二次运算。
        reference = normalize(case.reference_text)
        if len(answer) > 1024 or not 1 <= len(reference) <= 512:
            failures.append("transcript_out_of_bounds")
        else:
            m.edits = _distance(reference, answer)
            m.characters = len(reference)
            if m.edits:
                failures.append("transcript_mismatch")
    return failures, m
