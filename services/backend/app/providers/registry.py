"""不可变依赖注入注册表：组合根显式选实现，不读配置、不发探针、不自动兜底。

替换返回新快照，在途用例可继续使用原快照；禁用/撤权仍须调用前由应用层校验。
无全局可变容器、锁、事务或资源所有权；连接关闭由未来适配器/组合根负责。
"""

from dataclasses import dataclass, field
from typing import Generic, TypeVar, cast

from .chat import ChatProvider, StreamingChatProvider, StructuredChatProvider
from .common import Capability, ErrorCode, ProviderError, ServiceCapabilities, check
from .media import ASRProvider, DocumentParserProvider, OcrProvider
from .operations import DeviceProvider, PaymentProvider, PushProvider
from .retrieval import EmbeddingProvider, RerankProvider, SearchProvider, WebFetchProvider

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class ProviderKey(Generic[T]):
    """类型参数保留 resolve 的返回类型；运行时仅接受本模块的标准 key。"""

    kind: Capability


CHAT: ProviderKey[ChatProvider] = ProviderKey(Capability.CHAT)
SEARCH: ProviderKey[SearchProvider] = ProviderKey(Capability.SEARCH)
WEB_FETCH: ProviderKey[WebFetchProvider] = ProviderKey(Capability.WEB_FETCH)
DOCUMENT_PARSER: ProviderKey[DocumentParserProvider] = ProviderKey(Capability.DOCUMENT_PARSER)
OCR: ProviderKey[OcrProvider] = ProviderKey(Capability.OCR)
EMBEDDING: ProviderKey[EmbeddingProvider] = ProviderKey(Capability.EMBEDDING)
RERANK: ProviderKey[RerankProvider] = ProviderKey(Capability.RERANK)
ASR: ProviderKey[ASRProvider] = ProviderKey(Capability.ASR)
PUSH: ProviderKey[PushProvider] = ProviderKey(Capability.PUSH)
PAYMENT: ProviderKey[PaymentProvider] = ProviderKey(Capability.PAYMENT)
DEVICE: ProviderKey[DeviceProvider] = ProviderKey(Capability.DEVICE)

_PORTS = {
    Capability.CHAT: (CHAT, ChatProvider),
    Capability.SEARCH: (SEARCH, SearchProvider),
    Capability.WEB_FETCH: (WEB_FETCH, WebFetchProvider),
    Capability.DOCUMENT_PARSER: (DOCUMENT_PARSER, DocumentParserProvider),
    Capability.OCR: (OCR, OcrProvider),
    Capability.EMBEDDING: (EMBEDDING, EmbeddingProvider),
    Capability.RERANK: (RERANK, RerankProvider),
    Capability.ASR: (ASR, ASRProvider),
    Capability.PUSH: (PUSH, PushProvider),
    Capability.PAYMENT: (PAYMENT, PaymentProvider),
    Capability.DEVICE: (DEVICE, DeviceProvider),
}


@dataclass(frozen=True, slots=True)
class _Binding:
    kind: Capability
    provider: object = field(repr=False)
    capabilities: ServiceCapabilities


@dataclass(frozen=True, slots=True, init=False)
class ProviderRegistry:
    """生产容器拒绝标记为 __test_provider__ 的替身；测试须显式创建测试容器。

    这是组合根的误用保护，不是动态插件沙箱。不得载入不可信 Python 实现；真实
    适配器应在代码审查后注册。repr 始终隐藏实现对象，避免 SDK repr 泄露凭据。
    """

    _bindings: tuple[_Binding, ...] = field(default=(), repr=False)
    _testing: bool = False

    def __init__(self, *, testing: bool = False) -> None:
        check(type(testing) is bool)
        object.__setattr__(self, "_bindings", ())
        object.__setattr__(self, "_testing", testing)

    def with_provider(
        self, key: ProviderKey[T], provider: T, capabilities: ServiceCapabilities, *, replace: bool = False
    ) -> "ProviderRegistry":
        """显式替换返回新表；重复注册默认报错，失败不修改旧表或执行 provider。"""
        check(isinstance(key, ProviderKey) and isinstance(key.kind, Capability))
        check(key is _PORTS[key.kind][0])
        check(isinstance(capabilities, ServiceCapabilities) and capabilities.kind == key.kind)
        check(type(replace) is bool)
        check(isinstance(provider, _PORTS[key.kind][1]))
        check(self._testing or not getattr(provider, "__test_provider__", False))
        if key.kind == Capability.CHAT:
            check(capabilities.streaming is not True or isinstance(provider, StreamingChatProvider))
            check(capabilities.structured_output is not True or isinstance(provider, StructuredChatProvider))
            # 当前没有工具执行参数/结果协议，不能仅凭能力标签声称已支持工具调用。
            check(capabilities.tool_calls is not True)
        if capabilities.cancellation is True:
            check(callable(getattr(provider, "cancel", None)))
        check(replace or not any(b.kind == key.kind for b in self._bindings))
        updated = ProviderRegistry(testing=self._testing)
        object.__setattr__(
            updated,
            "_bindings",
            tuple(b for b in self._bindings if b.kind != key.kind)
            + (_Binding(key.kind, provider, capabilities),),
        )
        return updated

    def resolve(self, key: ProviderKey[T]) -> T:
        """缺失直接 not_configured；不寻找其它能力、其它路由或默认厂商。"""
        check(isinstance(key, ProviderKey) and isinstance(key.kind, Capability))
        check(key is _PORTS[key.kind][0])
        for binding in self._bindings:
            if binding.kind == key.kind:
                return cast(T, binding.provider)
        raise ProviderError(ErrorCode.NOT_CONFIGURED)

    def capabilities(self, key: ProviderKey[T]) -> ServiceCapabilities:
        self.resolve(key)
        return next(b.capabilities for b in self._bindings if b.kind == key.kind)
