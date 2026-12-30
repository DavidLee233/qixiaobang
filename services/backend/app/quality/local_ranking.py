"""对合成材料运行产品内置的纯 CPU 召回与重排。不得走运行时装配或使用任何用户库。"""

from hashlib import sha256

from app.modules.knowledge.local_vectors import HASH_VERSION, LocalHashRetrieval
from app.modules.knowledge.retrieval import Candidate, RetrievalSnapshot
from .contracts import Case, Result, Suite, V2

RANKER = f"{HASH_VERSION}:512:lexical-v1"


def _rank(query: str, candidates: tuple[Candidate, ...], *, rerank: bool) -> list[str]:
    """只传问题和候选正文，不给排序器看标注、金标顺序、参考回答或分值。"""
    strategy = LocalHashRetrieval(dimensions=512, rerank=rerank)
    request = RetrievalSnapshot(
        "fixture-tenant",
        "fixture-owner",
        query,
        candidates,
        strategy.spec,
        strategy.binding,
        min(3, len(candidates)) if rerank else len(candidates),
    )
    return [candidates[i].source_id for i in strategy.rank(request).positions]


def _run(case: Case, result: Result) -> Result:
    if case.labels is None:
        raise ValueError("missing candidate pool")
    # JSON 对象的字段顺序不参与指纹；同分时以指纹已绑定的候选列表顺序裁决。
    sources = case.labels.sources
    candidates = tuple(
        Candidate(
            source,
            1,
            source.split("#")[0],
            source.split("#")[1],
            sources[source],
            sha256(sources[source].encode()).hexdigest(),
            "fixture-owner",
        )
        for source in case.allowed_sources
    )
    # 两次独立计算走同一内置词项向量策略，第一次取全部正相似候选，第二次重排后取前三。
    return result.model_copy(
        update={
            "retrieved_ids": _rank(case.prompt, candidates, rerank=False),
            "ranked_ids": _rank(case.prompt, candidates, rerank=True),
        }
    )


def replay(suite: Suite, results: list[Result]) -> list[Result]:
    """仅替换已提交排序案例的排名，绝不构造缺答、改写回答或替换引用。"""
    if suite.version != V2:
        raise ValueError("synthetic suite required")
    targets = {case.id: case for case in suite.cases if case.group == "ranking"}
    return [_run(targets[row.case_id], row) if row.case_id in targets else row for row in results]
