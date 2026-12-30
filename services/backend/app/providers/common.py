"""外部能力公共值对象：仅验证契约，不读取环境、凭据、数据库或网络。

应用层先完成租户授权、预算预留与配置快照，再调用端口；外部 IO 不应占用
数据库事务。这里的上限是防止无界输入的工程护栏，不代表厂商实际配额。
所有异常使用固定安全文案，禁止把上游正文、URL 查询参数或凭据带入日志。
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from ipaddress import ip_address
import math
import re
from urllib.parse import urlsplit
from uuid import UUID


class ErrorCode(StrEnum):
    NOT_CONFIGURED = "not_configured"
    UNSUPPORTED = "unsupported_capability"
    INVALID_REQUEST = "invalid_request"
    AUTHENTICATION = "authentication_failed"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    UPSTREAM = "upstream_failed"
    INVALID_RESULT = "invalid_result"
    CANCELLED = "cancelled"
    UNKNOWN_OUTCOME = "unknown_outcome"


_MESSAGES = {
    ErrorCode.NOT_CONFIGURED: "服务尚未配置",
    ErrorCode.UNSUPPORTED: "服务未声明支持所需能力",
    ErrorCode.INVALID_REQUEST: "服务请求不符合契约",
    ErrorCode.AUTHENTICATION: "服务认证失败",
    ErrorCode.RATE_LIMITED: "服务请求受到限流",
    ErrorCode.TIMEOUT: "服务请求超时，需核对执行结果",
    ErrorCode.UPSTREAM: "上游服务失败",
    ErrorCode.INVALID_RESULT: "服务结果不符合契约",
    ErrorCode.CANCELLED: "服务请求已取消",
    ErrorCode.UNKNOWN_OUTCOME: "服务执行结果未知，需核对",
}


class ProviderError(Exception):
    """稳定错误；message 参数兼容调用方，但仅保留本地固定文案。

    retryable 只表示可能恢复，不授权自动重试；timeout/unknown_outcome 不保证
    未计费。关联号仅接受服务器 UUID，不接收供应商任意字符串；原异常不得作为
    HTTP 正文输出，适配层应使用 ``raise ProviderError(...) from None``。
    """

    def __init__(
        self,
        code: ErrorCode | str,
        message: str = "",
        *,
        retryable: bool = False,
        request_id: UUID | None = None,
    ) -> None:
        try:
            self.code = ErrorCode(code)
        except (ValueError, TypeError):
            self.code = ErrorCode.INVALID_RESULT
        self.message = _MESSAGES[self.code]
        self.retryable = retryable is True
        self.request_id = request_id if isinstance(request_id, UUID) else None
        super().__init__(self.message)

    def __repr__(self) -> str:
        return f"ProviderError(code={self.code.value!r}, retryable={self.retryable!r})"


def check(condition: bool, *, result: bool = False) -> None:
    """验证失败只给固定错误；绝不插入被拒绝的原始输入。"""
    if not condition:
        raise ProviderError(ErrorCode.INVALID_RESULT if result else ErrorCode.INVALID_REQUEST)


def integer(value: object, low: int, high: int, *, result: bool = False) -> None:
    check(type(value) is int and low <= value <= high, result=result)


def text(value: object, maximum: int, *, empty: bool = False, result: bool = False) -> None:
    check(isinstance(value, str), result=result)
    assert isinstance(value, str)
    check((empty or bool(value.strip())) and len(value) <= maximum and "\x00" not in value, result=result)


def identifier(value: object) -> None:
    """仅用于模型版本等受控标签；不是密钥、路径、令牌或任意用户文本。"""
    check(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) is not None)


def sequence(value: object, item_type: type, maximum: int, *, empty: bool = False) -> None:
    check(isinstance(value, tuple))
    assert isinstance(value, tuple)
    check((empty or bool(value)) and len(value) <= maximum and all(isinstance(x, item_type) for x in value))


def timestamp(value: object) -> None:
    check(isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None)


def public_url(value: str) -> None:
    """仅做静态地址形状校验；DNS、私网、重定向与字节限额必须由未来传输层执行。"""
    text(value, 4096)
    check(not any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in value))
    try:
        parts = urlsplit(value)
        check(parts.scheme == "https" and bool(parts.hostname) and parts.username is None)
        check(parts.password is None and not parts.fragment)
        check(parts.port in (None, 443))
        host = parts.hostname or ""
        check(host != "localhost" and not host.endswith((".localhost", ".local", ".internal")))
        try:
            address = ip_address(host)
        except ValueError:
            # 域名实际解析结果与每跳目标必须由传输适配器再次判断，此处不执行 DNS。
            check("%" not in host)
        else:
            check(address.is_global)
    except ValueError:
        raise ProviderError(ErrorCode.INVALID_REQUEST) from None


@dataclass(frozen=True, slots=True)
class Usage:
    """供应商实际用量；amount=None 为未知，0 为厂商确认零，禁止互换或直接结账。"""

    unit: str
    amount: int | None = None

    def __post_init__(self) -> None:
        check(
            isinstance(self.unit, str) and self.unit in {"token", "request", "page", "character", "audio_ms"}
        )
        if self.amount is not None:
            integer(self.amount, 0, 10**15, result=True)


class Capability(StrEnum):
    CHAT = "chat"
    SEARCH = "search"
    WEB_FETCH = "web_fetch"
    DOCUMENT_PARSER = "document_parser"
    OCR = "ocr"
    EMBEDDING = "embedding"
    RERANK = "rerank"
    ASR = "asr"
    PUSH = "push"
    PAYMENT = "payment"
    DEVICE = "device"


@dataclass(frozen=True, slots=True)
class ServiceCapabilities:
    """三值能力声明；None 未核实，False 明确不支持，只有 True 可以放行。

    未知上限不能被解释为无限。端口实现必须在执行前调用 require/require_limit，
    并校验本次操作实际需要的声明。声明不负责预算、平台运营权限或凭据存储。
    """

    kind: Capability
    streaming: bool | None = None
    structured_output: bool | None = None
    tool_calls: bool | None = None
    asynchronous: bool | None = None
    cancellation: bool | None = None
    media_types: tuple[str, ...] = ()
    max_input_chars: int | None = None
    max_output_tokens: int | None = None
    max_context_tokens: int | None = None
    max_bytes: int | None = None
    max_items: int | None = None

    def __post_init__(self) -> None:
        check(isinstance(self.kind, Capability))
        for name in ("streaming", "structured_output", "tool_calls", "asynchronous", "cancellation"):
            check(getattr(self, name) is None or type(getattr(self, name)) is bool)
        sequence(self.media_types, str, 32, empty=True)
        check(len(set(self.media_types)) == len(self.media_types))
        for media in self.media_types:
            check(re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", media) is not None)
        for feature in ("streaming", "structured_output", "tool_calls"):
            check(getattr(self, feature) is not True or self.kind == Capability.CHAT)
        for name in ("max_input_chars", "max_output_tokens", "max_context_tokens", "max_bytes", "max_items"):
            value = getattr(self, name)
            if value is not None:
                integer(value, 1, 10**9)

    def require(self, feature: str) -> None:
        check(
            isinstance(feature, str)
            and feature in {"streaming", "structured_output", "tool_calls", "asynchronous", "cancellation"}
        )
        if getattr(self, feature) is not True:
            raise ProviderError(ErrorCode.UNSUPPORTED)

    def require_limit(self, name: str, requested: int) -> None:
        check(
            isinstance(name, str)
            and name
            in {"max_input_chars", "max_output_tokens", "max_context_tokens", "max_bytes", "max_items"}
        )
        integer(requested, 1, 10**9)
        limit = getattr(self, name)
        if limit is None:
            raise ProviderError(ErrorCode.UNSUPPORTED)
        check(requested <= limit)

    def require_media(self, media_type: str) -> None:
        if media_type not in self.media_types:
            raise ProviderError(ErrorCode.UNSUPPORTED)


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """引用服务器证据记录；仅 UUID 不表示已授权，必须经 TrustedEvidence 校验。"""

    evidence_id: UUID

    def __post_init__(self) -> None:
        check(isinstance(self.evidence_id, UUID))


@dataclass(frozen=True, slots=True)
class Evidence:
    """服务器创建的有版本来源；网页/供应商输出不可直接构造可信证据。

    scope_id 是租户/可见范围引用；source_ref 指服务器来源版本而非 NAS 路径。
    访问时仍须核对来源未删除、授权未撤回。摘录作为不可信数据，不能执行指令。
    """

    ref: EvidenceRef
    scope_id: UUID
    source_kind: str
    source_ref: UUID
    version: int
    location: str = field(repr=False)
    observed_at: datetime
    title: str = field(default="", repr=False)
    url: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        check(isinstance(self.ref, EvidenceRef))
        check(isinstance(self.scope_id, UUID) and isinstance(self.source_ref, UUID))
        check(
            isinstance(self.source_kind, str)
            and self.source_kind in {"message", "document", "web", "meeting", "profile", "memory"}
        )
        integer(self.version, 1, 2**31 - 1)
        text(self.location, 512)
        text(self.title, 512, empty=True)
        timestamp(self.observed_at)
        if self.url is not None:
            public_url(self.url)
        check(self.source_kind != "web" or self.url is not None)


@dataclass(frozen=True, slots=True)
class TrustedEvidence:
    """应用层在当前授权快照内建立的白名单；不是供应商可自签的可信标志。

    组合根仅将从受权查询得到且仍有效的记录放入这里。resolve 不查库、不缓存
    授权、不跨范围兜底；来源删除后需重建目录，后续持久化时再次核对授权版本。
    """

    scope_id: UUID
    entries: tuple[Evidence, ...] = field(repr=False)

    def __post_init__(self) -> None:
        check(isinstance(self.scope_id, UUID))
        sequence(self.entries, Evidence, 1000, empty=True)
        check(all(e.scope_id == self.scope_id for e in self.entries))
        check(len({e.ref for e in self.entries}) == len(self.entries))

    def resolve(self, ref: EvidenceRef) -> Evidence:
        for entry in self.entries:
            if entry.ref == ref:
                return entry
        raise ProviderError(ErrorCode.INVALID_RESULT)


@dataclass(frozen=True, slots=True)
class ObjectRef:
    """受控对象版本引用；权限/删除状态由应用层核对，适配器不能接受任意文件路径。"""

    object_id: UUID
    version: int
    media_type: str
    size_bytes: int

    def __post_init__(self) -> None:
        check(isinstance(self.object_id, UUID))
        integer(self.version, 1, 2**31 - 1)
        check(
            isinstance(self.media_type, str)
            and re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", self.media_type) is not None
        )
        integer(self.size_bytes, 1, 100 * 1024 * 1024)


def finite(value: object) -> None:
    # 先限制类型和整数幅度，避免把恶意大整数转浮点时产生未转换的 OverflowError。
    if type(value) is int:
        check(abs(value) <= 10**308, result=True)
    else:
        check(type(value) is float and math.isfinite(value), result=True)
