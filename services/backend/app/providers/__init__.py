"""阶段三框架无关外部能力契约；无真实适配器、网络、环境变量或生产替身。

稳定聊天入口从本包导入，其余专属值对象从 chat/common/retrieval/media/operations
导入；registry 的标准类型 key 用于组合根注入。业务层不得依赖具体厂商 SDK。
"""

from .chat import ChatMessage, ChatProvider, ChatRequest, ChatResult, MissingChatProvider
from .common import (
    Capability,
    Evidence,
    EvidenceRef,
    ProviderError,
    ServiceCapabilities,
    TrustedEvidence,
    Usage,
)
from .media import ASRProvider, DocumentParserProvider, OcrProvider
from .operations import DeviceProvider, PaymentProvider, PushProvider
from .registry import ProviderRegistry
from .retrieval import EmbeddingProvider, RerankProvider, SearchProvider, WebFetchProvider

__all__ = [
    "ASRProvider",
    "Capability",
    "ChatMessage",
    "ChatProvider",
    "ChatRequest",
    "ChatResult",
    "DeviceProvider",
    "DocumentParserProvider",
    "EmbeddingProvider",
    "Evidence",
    "EvidenceRef",
    "MissingChatProvider",
    "OcrProvider",
    "PaymentProvider",
    "ProviderError",
    "ProviderRegistry",
    "PushProvider",
    "RerankProvider",
    "SearchProvider",
    "ServiceCapabilities",
    "TrustedEvidence",
    "Usage",
    "WebFetchProvider",
]
