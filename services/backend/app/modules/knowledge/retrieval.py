"""向量检索编排及不可变快照；只依赖共享提供方契约，不访问数据库/环境。

快照是服务器内部临时对象，含最小授权正文，不作为 HTTP DTO、长期授权凭证
或持久证据目录。提供方默认只能在事务外调用；同步门面只允许内置纯 CPU 基线。
来源版本和模型/维度/版本均绑定本次索引，计算失败不静默回落或重试其他服务。
"""

from dataclasses import dataclass, field
import math
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from app.providers.common import EvidenceRef, Usage, check, identifier, integer
from app.providers.retrieval import (
    EmbeddingProvider,
    EmbeddingRequest,
    RerankProvider,
    RerankRequest,
    TextChunk,
)
from .ports import Row


@dataclass(frozen=True)
class IndexSpec:
    """索引空间标识；任一字段变化均重建请求内索引，绝不复用旧坐标。"""

    model: str
    version: str
    dimensions: int

    def __post_init__(self) -> None:
        identifier(self.model)
        identifier(self.version)
        integer(self.dimensions, 1, 8192)


@dataclass(frozen=True)
class Candidate:
    """冻结来源身份与正文，避免提供方靠返回自选文本或其它来源绕过授权。"""

    source_id: str
    version: int
    title: str = field(repr=False)
    locator: str
    text: str = field(repr=False)
    fingerprint: str
    owner_id: str

    @classmethod
    def from_row(cls, row: Row) -> "Candidate":
        return cls(**{key: row[key] for key in cls.__dataclass_fields__})

    def row(self) -> Row:
        return {**self.ref(), "text": self.text}

    def ref(self) -> Row:
        return {
            "kind": "knowledge",
            "source_id": self.source_id,
            "version": self.version,
            "title": self.title,
            "locator": self.locator,
            "fingerprint": self.fingerprint,
            "owner_id": self.owner_id,
        }


@dataclass(frozen=True)
class RetrievalSnapshot:
    """仅限同一认证主体、同一策略实例完成；事务结束后仍必须重验授权。"""

    tenant_id: str
    user_id: str
    query: str = field(repr=False)
    candidates: tuple[Candidate, ...] = field(repr=False)
    spec: IndexSpec
    binding: UUID
    limit: int
    ticket: UUID = field(default_factory=uuid4)


@dataclass(frozen=True)
class RetrievalRanking:
    """只返回快照内下标及用量，不接受提供方的正文或来源元数据。"""

    ticket: UUID
    positions: tuple[int, ...]
    embedding_usage: Usage | None = None
    rerank_usage: Usage | None = None


def unit_vector(vector: tuple[float, ...]) -> tuple[float, ...]:
    """稳定归一化以执行余弦相似度；零向量不命中，有限大数不溢出。"""
    check(all(type(value) in (int, float) and math.isfinite(value) for value in vector), result=True)
    scale = max((abs(value) for value in vector), default=0)
    if scale == 0:
        return tuple(0.0 for _ in vector)
    scaled = tuple(value / scale for value in vector)
    norm = math.sqrt(math.fsum(value * value for value in scaled))
    return tuple(value / norm for value in scaled)


class VectorRetrieval:
    """可注入共享 Embedding/RerankProvider 的真实余弦检索。

    默认离线两事务路径：先授权取样本、事务外 embed/rerank、后重验。
    provider 可为合成响应；并不据此宣称实际语义服务可用。一次批次包含查询和
    全部候选，最多 128 项；不重试、不记日志、不持久化正文或向量。用量随排名
    返回供未来账务整合，当前不结账、不发起收费服务。
    """

    def __init__(
        self,
        embedding: EmbeddingProvider,
        spec: IndexSpec,
        rerank: RerankProvider | None = None,
        *,
        candidate_limit: int = 64,
    ):
        integer(candidate_limit, 1, 127)
        self.embedding, self.spec, self.rerank = embedding, spec, rerank
        self.candidate_limit = candidate_limit
        self.binding = uuid4()

    def supports_sync(self) -> bool:
        """只认固定内置具体类型及其端口，不信任任意提供方的 local 声明。

        延迟导入避免策略和内置适配器互相导入时未定义；不读取环境或装配服务。
        应用层显式调用基类方法，子类覆写不能扩大同步调用权限。
        """
        from .local_vectors import LocalHashEmbedding, LocalHashRetrieval, LocalLexicalRerank

        return (
            type(self) is LocalHashRetrieval
            and type(self.embedding) is LocalHashEmbedding
            and (self.rerank is None or type(self.rerank) is LocalLexicalRerank)
        )

    def rank(self, snapshot: RetrievalSnapshot) -> RetrievalRanking:
        check(snapshot.binding == self.binding and snapshot.spec == self.spec)
        check(len(snapshot.candidates) <= self.candidate_limit)
        if not snapshot.candidates:
            return RetrievalRanking(snapshot.ticket, ())
        # UUID 仅为本次端口关联号，包含权属、版本、位置和指纹；不是授权证明。
        # 不向提供方传 tenant/owner 明文，提供方也不能决定最终响应来源字段。
        batch_id = uuid4()
        evidence = EvidenceRef(batch_id)
        query = TextChunk(uuid5(batch_id, "query"), snapshot.query, evidence)
        candidates = tuple(
            TextChunk(
                uuid5(NAMESPACE_URL, repr((snapshot.tenant_id, candidate, self.spec))),
                candidate.title + "\n" + candidate.text,
                evidence,
            )
            for candidate in snapshot.candidates
        )
        request = EmbeddingRequest(
            (query, *candidates),
            self.spec.model,
            self.spec.version,
            self.spec.dimensions,
        )
        result = self.embedding.embed(request)
        result.validate_for(request)
        vectors = tuple(unit_vector(vector) for vector in result.vectors)
        scores = [math.fsum(a * b for a, b in zip(vectors[0], vector)) for vector in vectors[1:]]
        positions = sorted((i for i, score in enumerate(scores) if score > 0), key=lambda i: (-scores[i], i))
        if not positions or self.rerank is None:
            return RetrievalRanking(snapshot.ticket, tuple(positions[: snapshot.limit]), result.usage)
        rerank_request = RerankRequest(
            snapshot.query,
            tuple(candidates[i] for i in positions),
            min(snapshot.limit, len(positions)),
        )
        reranked = self.rerank.rerank(rerank_request)
        reranked.validate_for(rerank_request)
        allowed = {candidates[i].chunk_id: i for i in positions}
        # 按分数排序；同分保持向量阶段的稳定次序，不依赖厂商返回顺序。
        prior = {i: order for order, i in enumerate(positions)}
        ordered = sorted(reranked.candidates, key=lambda item: (-item.score, prior[allowed[item.chunk_id]]))
        return RetrievalRanking(
            snapshot.ticket,
            tuple(allowed[item.chunk_id] for item in ordered),
            result.usage,
            reranked.usage,
        )
