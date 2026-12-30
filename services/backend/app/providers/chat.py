"""生成端口：保持已冻结的同步 API；流式/结构化作为独立可选端口，不能静默降级。"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .common import EvidenceRef, ProviderError, check, integer, sequence, text


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: str
    content: str = field(repr=False)

    def __post_init__(self) -> None:
        check(isinstance(self.role, str) and self.role in {"system", "user", "assistant", "tool"})
        text(self.content, 131072)


@dataclass(frozen=True, slots=True)
class ChatRequest:
    messages: tuple[ChatMessage, ...] = field(repr=False)
    max_output_tokens: int

    def __post_init__(self) -> None:
        sequence(self.messages, ChatMessage, 256)
        check(sum(len(m.content) for m in self.messages) <= 262144)
        integer(self.max_output_tokens, 1, 131072)


@dataclass(frozen=True, slots=True)
class ChatResult:
    text: str = field(repr=False)
    input_tokens: int | None = None
    output_tokens: int | None = None
    evidence_refs: tuple[EvidenceRef, ...] = ()

    def __post_init__(self) -> None:
        text(self.text, 1048576, empty=True, result=True)
        for value in (self.input_tokens, self.output_tokens):
            if value is not None:
                integer(value, 0, 10**12, result=True)
        sequence(self.evidence_refs, EvidenceRef, 1000, empty=True)


@runtime_checkable
class ChatProvider(Protocol):
    """实现必须先核对配置/能力/预算；不自行重试、结账或切换供应商。"""

    def generate(self, request: ChatRequest) -> ChatResult: ...


class MissingChatProvider:
    """没有真实配置时明确失败，禁止返回模拟答案或假零用量。"""

    def generate(self, request: ChatRequest) -> ChatResult:
        raise ProviderError(code="not_configured", message="服务尚未配置")


@dataclass(frozen=True, slots=True)
class ChatStreamEvent:
    """delta 只含增量，completed 只含最终结果；流中断且未完成不能当成功结算。"""

    kind: str
    delta: str = field(default="", repr=False)
    result: ChatResult | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        check(isinstance(self.kind, str) and self.kind in {"delta", "completed"}, result=True)
        text(self.delta, 65536, empty=True, result=True)
        check(
            (self.kind == "delta" and self.result is None and bool(self.delta))
            or (self.kind == "completed" and isinstance(self.result, ChatResult) and not self.delta),
            result=True,
        )


@runtime_checkable
class StreamingChatProvider(ChatProvider, Protocol):
    """调用前必须 require('streaming')；调用方验证恰好一个终结事件及序列顺序。"""

    def stream(self, request: ChatRequest) -> Iterator[ChatStreamEvent]: ...


@runtime_checkable
class CancellableProvider(Protocol):
    """取消是尽力而为；True 仅表示受理，不表示没有执行或没有成本。"""

    def cancel(self, job_id: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class StructuredChatRequest:
    """schema_id 引用服务器版本化 Schema；不接受供应商/用户传入任意执行规则。"""

    chat: ChatRequest
    schema_id: str

    def __post_init__(self) -> None:
        from .common import identifier

        check(isinstance(self.chat, ChatRequest))
        identifier(self.schema_id)


@runtime_checkable
class StructuredChatProvider(ChatProvider, Protocol):
    """返回 JSON 文本仍需应用层按 schema_id 验证，不能凭可解析即认定事实正确。"""

    def generate_structured(self, request: StructuredChatRequest) -> ChatResult: ...
