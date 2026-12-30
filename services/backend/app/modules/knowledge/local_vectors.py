"""无需下载模型的本地词项 hash 向量及词面重排基线，明确不具备语义理解。

确定性词频映射到固定维度后实际计算余弦相似度；hash 冲突可能造成误召回，
同义词/跨语言/推理能力不在本基线承诺内。没有网络、磁盘、私密配置或计费。
"""

from collections import Counter
import hashlib
import math
import re

from app.providers.common import Usage, check
from app.providers.retrieval import (
    EmbeddingRequest,
    EmbeddingResult,
    RankedCandidate,
    RerankRequest,
    RerankResult,
)
from .domain import query_terms
from .retrieval import IndexSpec, VectorRetrieval, unit_vector

HASH_MODEL = "local-term-hash"
HASH_VERSION = "cjk-bigram-tf-v1"


def terms(content: str) -> list[str]:
    """英文按词，中文按相邻双字；单字串保留单字，不裁剪文档为查询的 32 项。"""
    result: list[str] = []
    for token in re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_-]*", content.lower()):
        if re.fullmatch(r"[\u3400-\u9fff]{2,}", token):
            result.extend(token[i : i + 2] for i in range(len(token) - 1))
        else:
            result.append(token)
    return result


class LocalHashEmbedding:
    """实现共享端口；无模型权重，以 log 词频减轻重复堆词，输出单位向量。

    SHA-256 仅作稳定桶映射，不是以整段文本摘要伪造相似度。逐词累加得到
    实际数值向量；模型/分词版本/维度必须匹配，未知模型不冒充成功。
    """

    def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        check(request.model == HASH_MODEL and request.version == HASH_VERSION)
        vectors: list[tuple[float, ...]] = []
        for chunk in request.chunks:
            vector = [0.0] * request.dimensions
            for term, count in Counter(terms(chunk.content)).items():
                bucket = (
                    int.from_bytes(hashlib.sha256(term.encode("utf-8")).digest()[:8]) % request.dimensions
                )
                vector[bucket] += 1 + math.log(count)
            vectors.append(unit_vector(tuple(vector)))
        return EmbeddingResult(
            tuple(chunk.chunk_id for chunk in request.chunks),
            tuple(vectors),
            request.model,
            request.version,
            request.dimensions,
            Usage("character", sum(len(chunk.content) for chunk in request.chunks)),
        )


class LocalLexicalRerank:
    """明确的词面重排：标题加权、查询覆盖和完整短语；不是交叉编码语义模型。"""

    def rerank(self, request: RerankRequest) -> RerankResult:
        words = query_terms(request.query)
        ranked = []
        for candidate in request.candidates:
            title, _, body = candidate.content.lower().partition("\n")
            score = sum(3 * (word in title) + (word in body) for word in words)
            score += 2 * (request.query.lower() in candidate.content.lower())
            ranked.append(RankedCandidate(candidate.chunk_id, float(score)))
        ranked.sort(key=lambda item: -item.score)
        return RerankResult(tuple(ranked[: request.limit]), Usage("request", 0))


class LocalHashRetrieval(VectorRetrieval):
    """同步门面唯一内置向量策略，仅装配纯 CPU 端口，不能传入外部提供方。

    需要替换 embedding/rerank 时使用 VectorRetrieval 和事务外三步路径；不允许
    以声明 local 为由将任意注入代码置于数据库锁内。
    """

    def __init__(self, *, dimensions: int = 512, candidate_limit: int = 64, rerank: bool = True):
        super().__init__(
            LocalHashEmbedding(),
            IndexSpec(HASH_MODEL, HASH_VERSION, dimensions),
            LocalLexicalRerank() if rerank else None,
            candidate_limit=candidate_limit,
        )
