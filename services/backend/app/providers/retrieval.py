"""搜索、网页与向量端口；调用前先授权和降敏，不把搜索摘要伪装为全文证据。"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from .common import (
    EvidenceRef,
    Usage,
    check,
    finite,
    identifier,
    integer,
    public_url,
    sequence,
    text,
    timestamp,
)


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str = field(repr=False)
    limit: int = 10
    language: str = "zh"
    since: datetime | None = None
    until: datetime | None = None

    def __post_init__(self) -> None:
        text(self.query, 2048)
        integer(self.limit, 1, 50)
        identifier(self.language)
        for value in (self.since, self.until):
            if value is not None:
                timestamp(value)
        check(self.since is None or self.until is None or self.since <= self.until)


@dataclass(frozen=True, slots=True)
class SearchHit:
    title: str = field(repr=False)
    url: str = field(repr=False)
    snippet: str = field(repr=False)
    fetched_at: datetime
    published_at: datetime | None = None

    def __post_init__(self) -> None:
        text(self.title, 512)
        public_url(self.url)
        text(self.snippet, 8192, empty=True)
        timestamp(self.fetched_at)
        if self.published_at is not None:
            timestamp(self.published_at)


@dataclass(frozen=True, slots=True)
class SearchResult:
    """空 hits 是成功但无结果；不包含可信 Evidence ID，由服务端另行登记。"""

    hits: tuple[SearchHit, ...] = field(repr=False)
    usage: Usage = Usage("request")

    def __post_init__(self) -> None:
        sequence(self.hits, SearchHit, 50, empty=True)
        check(isinstance(self.usage, Usage), result=True)

    def validate_for(self, request: SearchRequest) -> None:
        check(len(self.hits) <= request.limit, result=True)


@runtime_checkable
class SearchProvider(Protocol):
    def search(self, request: SearchRequest) -> SearchResult: ...


@dataclass(frozen=True, slots=True)
class WebFetchRequest:
    url: str = field(repr=False)
    max_bytes: int = 1048576

    def __post_init__(self) -> None:
        public_url(self.url)
        integer(self.max_bytes, 1, 10 * 1048576)


@dataclass(frozen=True, slots=True)
class WebFetchResult:
    """fingerprint 是受控网页适配器生成的内容版本标识。

    本对象只校验结果结构与请求字节预算；实际下载、地址校验和内容指纹
    由基础设施适配器完成。结果对象存在不代表真实站点已通过联调。
    """

    final_url: str = field(repr=False)
    content: str = field(repr=False)
    fetched_at: datetime
    fingerprint: str
    usage: Usage = Usage("request")

    def __post_init__(self) -> None:
        public_url(self.final_url)
        text(self.content, 1048576, empty=True, result=True)
        timestamp(self.fetched_at)
        identifier(self.fingerprint)
        check(isinstance(self.usage, Usage), result=True)

    def validate_for(self, request: WebFetchRequest) -> None:
        # 解码后正文也不可超过本次字节预算；下载过程仍须独立限制压缩/原始字节。
        check(len(self.content.encode("utf-8")) <= request.max_bytes, result=True)


@runtime_checkable
class WebFetchProvider(Protocol):
    """适配器须逐跳限制 URL/DNS/实际字节与媒体类型，禁止内网及绕过站点认证。"""

    def fetch(self, request: WebFetchRequest) -> WebFetchResult: ...


@dataclass(frozen=True, slots=True)
class TextChunk:
    chunk_id: UUID
    content: str = field(repr=False)
    evidence: EvidenceRef

    def __post_init__(self) -> None:
        check(isinstance(self.chunk_id, UUID) and isinstance(self.evidence, EvidenceRef))
        text(self.content, 32768)


@dataclass(frozen=True, slots=True)
class EmbeddingRequest:
    chunks: tuple[TextChunk, ...] = field(repr=False)
    model: str
    version: str
    dimensions: int

    def __post_init__(self) -> None:
        sequence(self.chunks, TextChunk, 128)
        check(len({c.chunk_id for c in self.chunks}) == len(self.chunks))
        check(sum(len(c.content) for c in self.chunks) <= 262144)
        identifier(self.model)
        identifier(self.version)
        integer(self.dimensions, 1, 8192)


@dataclass(frozen=True, slots=True)
class EmbeddingResult:
    chunk_ids: tuple[UUID, ...]
    vectors: tuple[tuple[float, ...], ...] = field(repr=False)
    model: str
    version: str
    dimensions: int
    usage: Usage = Usage("token")

    def __post_init__(self) -> None:
        sequence(self.chunk_ids, UUID, 128)
        check(len(set(self.chunk_ids)) == len(self.chunk_ids), result=True)
        sequence(self.vectors, tuple, 128)
        check(len(self.chunk_ids) == len(self.vectors), result=True)
        identifier(self.model)
        identifier(self.version)
        integer(self.dimensions, 1, 8192, result=True)
        for vector in self.vectors:
            check(len(vector) == self.dimensions, result=True)
            for number in vector:
                finite(number)
        check(isinstance(self.usage, Usage), result=True)

    def validate_for(self, request: EmbeddingRequest) -> None:
        """持久化前检查顺序、模型、版本和维度，防止旧向量混入新索引。"""
        check(
            self.chunk_ids == tuple(c.chunk_id for c in request.chunks)
            and (self.model, self.version, self.dimensions)
            == (request.model, request.version, request.dimensions),
            result=True,
        )


@runtime_checkable
class EmbeddingProvider(Protocol):
    def embed(self, request: EmbeddingRequest) -> EmbeddingResult: ...


@dataclass(frozen=True, slots=True)
class RerankRequest:
    query: str = field(repr=False)
    candidates: tuple[TextChunk, ...] = field(repr=False)
    limit: int = 10

    def __post_init__(self) -> None:
        text(self.query, 2048)
        sequence(self.candidates, TextChunk, 128)
        check(len({c.chunk_id for c in self.candidates}) == len(self.candidates))
        check(sum(len(c.content) for c in self.candidates) <= 262144)
        integer(self.limit, 1, len(self.candidates))


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    chunk_id: UUID
    score: float

    def __post_init__(self) -> None:
        check(isinstance(self.chunk_id, UUID), result=True)
        finite(self.score)


@dataclass(frozen=True, slots=True)
class RerankResult:
    candidates: tuple[RankedCandidate, ...]
    usage: Usage = Usage("request")

    def __post_init__(self) -> None:
        sequence(self.candidates, RankedCandidate, 128, empty=True)
        check(len({c.chunk_id for c in self.candidates}) == len(self.candidates), result=True)
        check(isinstance(self.usage, Usage), result=True)

    def validate_for(self, request: RerankRequest) -> None:
        """拒绝供应商补入未授权候选；分数是供应商相关的有限实数，不跨厂商比较。"""
        allowed = {c.chunk_id for c in request.candidates}
        check(len(self.candidates) <= request.limit, result=True)
        check(all(c.chunk_id in allowed for c in self.candidates), result=True)


@runtime_checkable
class RerankProvider(Protocol):
    def rerank(self, request: RerankRequest) -> RerankResult: ...
