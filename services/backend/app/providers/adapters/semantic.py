"""厂商无关的语义协议适配：只做显式快照下的一次受控 HTTP 请求。

Embedding 声明 openai_embeddings：POST {base_url}/embeddings，发送 model、
input、dimensions、encoding_format=float；返回 model、data[index, embedding]、
usage[prompt_tokens, total_tokens]。响应可乱序，但 index 必须完整且唯一。version
是运营固定的索引空间标签，不冒充上游版本证明；上游若返回 version/dimensions，
也必须与快照一致。data 的 object/list 标签按 OpenAI 形状核对。

重排声明本地 generic_rerank_v1（不宣称任何真实厂商兼容）：POST {base_url}/rerank，
发送 model、query、documents[{id: UUID字符串, text}]、top_n；返回 model、
results[{index: 从零开始的输入位置, id: 对应UUID字符串, relevance_score: 有限数}]。
结果按分数降序，可少于 top_n 或为空；index 和 id 必须同时匹配授权候选。
usage 为 {unit: 与配置相同的 token/request, amount: 非负整数或null}，缺失保持未知。

调用方负责每次授权、最小化正文、来源版本、预算预留及返回后的重验/结算；外部
IO 必须在数据库事务外。本模块不读环境/文件/数据库，不注册默认服务，不开启
自动调用，不缓存正文或向量。构造不解析 DNS；正式发送唯一复用 PinnedSender，
保留 HTTPS/精确白名单/公网固定DNS/原域名TLS/禁代理/无跳转和无自动重试。
超时或断流可能已产生费用；既不切换厂商，也不按请求长度猜测或补零计量。
"""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
import json
import time
from urllib.parse import urlsplit

import httpx

from app.providers.common import (
    ErrorCode,
    ProviderError,
    Usage,
    check,
    finite,
    identifier,
    integer,
)
from app.providers.retrieval import (
    EmbeddingProvider,
    EmbeddingRequest,
    EmbeddingResult,
    RankedCandidate,
    RerankProvider,
    RerankRequest,
    RerankResult,
)

from ._http import MAX_RESPONSE_BYTES, ConnectionConfig, Sender, _status, json_object, sender_for
from .evidence_http import safe_host


@dataclass(frozen=True, slots=True)
class EmbeddingAdapterConfig(ConnectionConfig):
    """索引空间固定到模型、版本、维度；api_key/base_url 沿用隐藏 repr。

    无默认地址/凭据/模型。版本仅由受信控制面管理，修改任一空间参数应重建索引。
    白名单额外沿用证据适配器的规范域名检查，不接受 IP、通配符或内网后缀。
    """

    version: str
    dimensions: int
    protocol: str = "openai_embeddings"

    def __post_init__(self) -> None:
        _validate_config(self)
        identifier(self.version)
        integer(self.dimensions, 1, 8192)
        if self.protocol != "openai_embeddings":
            raise ProviderError(ErrorCode.UNSUPPORTED)


@dataclass(frozen=True, slots=True)
class RerankAdapterConfig(ConnectionConfig):
    """重排没有请求级模型参数，故由冻结配置固定模型及计量单位。

    unit 必须由运营按实际协议声明；适配器不能让响应临时改变结算单位。
    token 模式必须显式设 usage_unit='token'，默认 request 也不默认计一次。
    """

    protocol: str = "generic_rerank_v1"
    usage_unit: str = "request"

    def __post_init__(self) -> None:
        _validate_config(self)
        check(self.usage_unit in ("token", "request"))
        if self.protocol != "generic_rerank_v1":
            raise ProviderError(ErrorCode.UNSUPPORTED)


def _validate_config(config: ConnectionConfig) -> None:
    """纯静态检查；注入合成 sender 也不能绕过 HTTPS/白名单配置约束。"""
    ConnectionConfig.__post_init__(config)
    identifier(config.model_id)
    check(all(safe_host(host) for host in config.allowed_hosts))
    parts = urlsplit(config.base_url)
    check(parts.netloc.lower() in (parts.hostname, f"{parts.hostname}:443"))


class SemanticObservedError(ProviderError):
    """完整响应的计量可靠、正文不合法时，供调用方单独核对已经发生的费用。

    不携带响应/正文/凭据，且不返回可持久化的向量或排名。只有非未知计量可构造；
    截止、断流、畸形 JSON、重复键及坏计量一律不能生成此凭证。应用层仍须按
    自己的许可/预算/单位核对，不能因捕获此错误而自动重试或提交失败正文。
    """

    def __init__(self, usage: Usage) -> None:
        check(
            isinstance(usage, Usage) and usage.unit in ("token", "request") and usage.amount is not None,
            result=True,
        )
        self._usage = usage
        super().__init__(ErrorCode.INVALID_RESULT)

    @property
    def usage(self) -> Usage:
        return self._usage

    def __repr__(self) -> str:
        return "SemanticObservedError(code='invalid_result')"


def build_embedding(config: EmbeddingAdapterConfig, sender: Sender | None = None) -> EmbeddingProvider:
    """只装配端口，不自动执行；sender 是受信测试/基础设施入口，不是 HTTP 入参。"""
    check(isinstance(config, EmbeddingAdapterConfig))
    return _Embedding(config, sender_for(config, sender))


def build_rerank(config: RerankAdapterConfig, sender: Sender | None = None) -> RerankProvider:
    """只装配明确的重排协议；未配置不会搜索环境、探测厂商或回退本地排名。"""
    check(isinstance(config, RerankAdapterConfig))
    return _Rerank(config, sender_for(config, sender))


class _Embedding:
    def __init__(self, config: EmbeddingAdapterConfig, sender: Sender) -> None:
        self._config, self._sender = config, sender

    def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        """发送前拒绝索引空间不匹配；不向上游发送内部证据/分块 ID。"""
        check(isinstance(request, EmbeddingRequest))
        config = self._config
        check(
            (request.model, request.version, request.dimensions)
            == (config.model_id, config.version, config.dimensions)
        )
        return _post(
            config,
            self._sender,
            "/embeddings",
            {
                "model": config.model_id,
                "input": [chunk.content for chunk in request.chunks],
                "dimensions": config.dimensions,
                "encoding_format": "float",
            },
            lambda raw: _parse_embedding(raw, request),
        )


class _Rerank:
    def __init__(self, config: RerankAdapterConfig, sender: Sender) -> None:
        self._config, self._sender = config, sender

    def rerank(self, request: RerankRequest) -> RerankResult:
        """只发送选中候选的 ID/文本，引用和其它企业/用户元数据均不外发。"""
        check(isinstance(request, RerankRequest))
        return _post(
            self._config,
            self._sender,
            "/rerank",
            {
                "model": self._config.model_id,
                "query": request.query,
                "documents": [
                    {"id": str(chunk.chunk_id), "text": chunk.content} for chunk in request.candidates
                ],
                "top_n": request.limit,
            },
            lambda raw: _parse_rerank(raw, request, self._config),
        )


def _post[ResultT](
    config: ConnectionConfig,
    sender: Sender,
    suffix: str,
    body: dict[str, object],
    parser: Callable[[bytes], ResultT],
) -> ResultT:
    """复用现有 HTTP 安全边界；本地有界解析覆盖成功及已知计量失败两条路径。

    共享 send_json 返回 ChatResult，不能通过类型强转伪装成语义结果，所以保留
    独立薄循环，复用 ConnectionConfig/Sender/sender_for/_status。上限仍为共享
    1 MiB 原始响应，不能保证任意最大批次均装得下；调用方应显式缩小批次。
    Content-Length 只用于提前拒绝及完整性核对，累计字节限制始终执行。退出时
    关闭响应；PinnedSender 另负责连接池和阻塞 IO 硬截止。无持久资源需要清理。
    """
    started = time.monotonic()

    def remaining() -> float:
        budget = config.timeout_seconds - (time.monotonic() - started)
        if budget <= 0:
            raise ProviderError(ErrorCode.TIMEOUT)
        return budget

    try:
        outgoing = httpx.Request(
            "POST",
            config.base_url.rstrip("/") + suffix,
            headers={
                "Authorization": "Bearer " + config.api_key,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            json=body,
        )
        with sender(outgoing, timeout=remaining()) as response, closing(response):
            remaining()
            _status(response.status_code)
            check(
                response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                == "application/json",
                result=True,
            )
            check(
                response.headers.get("content-encoding", "identity").strip().lower() == "identity",
                result=True,
            )
            length = response.headers.get("content-length")
            if length is not None:
                check(
                    length.isascii()
                    and length.isdecimal()
                    and len(length) <= 12
                    and int(length) <= MAX_RESPONSE_BYTES,
                    result=True,
                )
            raw = bytearray()
            for chunk in response.iter_raw():
                remaining()
                check(len(raw) + len(chunk) <= MAX_RESPONSE_BYTES, result=True)
                raw.extend(chunk)
            remaining()
            check(length is None or int(length) == len(raw), result=True)
            try:
                result = parser(bytes(raw))
            except ProviderError:
                # 即使解析发现已知计量，超时仍优先作为未知结果，不能提前放行凭证。
                remaining()
                raise
            remaining()
            return result
    except SemanticObservedError as exc:
        raise SemanticObservedError(exc.usage) from None
    except ProviderError as exc:
        # 即使上游 helper 标记可恢复，本协议也不授予自动重试；不保留任意关联号。
        raise ProviderError(exc.code) from None
    except (httpx.TimeoutException, TimeoutError):
        raise ProviderError(ErrorCode.TIMEOUT) from None
    except (httpx.TransportError, OSError):
        raise ProviderError(ErrorCode.UNKNOWN_OUTCOME) from None
    except (ValueError, TypeError, RecursionError, UnicodeError, OverflowError, httpx.HTTPError):
        raise ProviderError(ErrorCode.INVALID_RESULT) from None
    except Exception:
        # 注入的受信传输也可能在受理后异常；固定错误不得夹带 Key 或用户正文。
        raise ProviderError(ErrorCode.UNKNOWN_OUTCOME) from None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """嵌套对象同样拒绝重复键，避免模型、下标或用量具有多种解释。"""
    result: dict[str, object] = {}
    for key, value in pairs:
        check(key not in result, result=True)
        result[key] = value
    return result


def _object(raw: bytes) -> dict[str, object]:
    """沿用共享 JSON 对象/错误/非标准数字校验，再补全重复键检查。"""
    json_object(raw)
    value: object = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    assert isinstance(value, dict)
    return value


def _amount(value: object) -> int | None:
    """未知保持 None；与共享 Usage 的 10**15 上限一致，不接受 bool/浮点/字符串。"""
    if value is None:
        return None
    integer(value, 0, 10**15, result=True)
    assert isinstance(value, int)
    return value


def _embedding_usage(value: object) -> Usage:
    """必须完整且一致的 prompt/total 才是可靠计量；不按文本或向量个数估算。

    Embedding 没有生成 token，完整响应的 total 必须等于 prompt；可选
    completion_tokens 必须确认为零。缺失/null/空对象仍未知，坏字段则拒绝。
    """
    if value is None:
        return Usage("token")
    check(isinstance(value, dict), result=True)
    assert isinstance(value, dict)
    prompt, total = _amount(value.get("prompt_tokens")), _amount(value.get("total_tokens"))
    if "completion_tokens" in value:
        check(_amount(value["completion_tokens"]) == 0, result=True)
    if prompt is not None and total is not None:
        check(prompt == total, result=True)
        return Usage("token", total)
    return Usage("token")


def _rerank_usage(value: object, unit: str) -> Usage:
    """本地重排协议只认显式单位/计量，不认文档数、total_tokens 或任意厂商字段。"""
    if value is None or value == {}:
        return Usage(unit)
    check(isinstance(value, dict), result=True)
    assert isinstance(value, dict)
    check(value.get("unit") == unit, result=True)
    return Usage(unit, _amount(value.get("amount")))


def _with_usage[ResultT](usage: Usage, parse_body: Callable[[], ResultT]) -> ResultT:
    """只在可信完整 JSON 的合法计量独立验证后保留费用，正文失败仍然是失败。"""
    try:
        return parse_body()
    except (ProviderError, ValueError, TypeError, UnicodeError, OverflowError):
        if usage.amount is not None:
            raise SemanticObservedError(usage) from None
        raise ProviderError(ErrorCode.INVALID_RESULT) from None


def _parse_embedding(raw: bytes, request: EmbeddingRequest) -> EmbeddingResult:
    data = _object(raw)
    usage = _embedding_usage(data.get("usage"))

    def parse_body() -> EmbeddingResult:
        check(data.get("model") == request.model and data.get("object") == "list", result=True)
        if "version" in data:
            check(data["version"] == request.version, result=True)
        if "dimensions" in data:
            integer(data["dimensions"], request.dimensions, request.dimensions, result=True)
        rows = data.get("data")
        check(isinstance(rows, list) and len(rows) == len(request.chunks), result=True)
        assert isinstance(rows, list)
        by_index: dict[int, tuple[float, ...]] = {}
        for row in rows:
            check(isinstance(row, dict), result=True)
            assert isinstance(row, dict)
            index = row.get("index")
            integer(index, 0, len(request.chunks) - 1, result=True)
            assert isinstance(index, int)
            check(index not in by_index and row.get("object") == "embedding", result=True)
            vector = row.get("embedding")
            check(isinstance(vector, list) and len(vector) == request.dimensions, result=True)
            assert isinstance(vector, list)
            for number in vector:
                finite(number)
            by_index[index] = tuple(float(number) for number in vector)
        result = EmbeddingResult(
            tuple(chunk.chunk_id for chunk in request.chunks),
            tuple(by_index[index] for index in range(len(request.chunks))),
            request.model,
            request.version,
            request.dimensions,
            usage,
        )
        result.validate_for(request)
        return result

    return _with_usage(usage, parse_body)


def _parse_rerank(raw: bytes, request: RerankRequest, config: RerankAdapterConfig) -> RerankResult:
    data = _object(raw)
    usage = _rerank_usage(data.get("usage"), config.usage_unit)

    def parse_body() -> RerankResult:
        check(data.get("model") == config.model_id, result=True)
        rows = data.get("results")
        check(isinstance(rows, list) and len(rows) <= request.limit, result=True)
        assert isinstance(rows, list)
        seen: set[int] = set()
        ranked: list[RankedCandidate] = []
        for row in rows:
            check(isinstance(row, dict), result=True)
            assert isinstance(row, dict)
            index = row.get("index")
            integer(index, 0, len(request.candidates) - 1, result=True)
            assert isinstance(index, int)
            check(index not in seen, result=True)
            chunk_id = request.candidates[index].chunk_id
            check(row.get("id") == str(chunk_id), result=True)
            score = row.get("relevance_score")
            finite(score)
            assert isinstance(score, (int, float))
            check(not ranked or score <= ranked[-1].score, result=True)
            ranked.append(RankedCandidate(chunk_id, float(score)))
            seen.add(index)
        result = RerankResult(tuple(ranked), usage)
        result.validate_for(request)
        return result

    return _with_usage(usage, parse_body)
