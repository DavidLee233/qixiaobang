"""厂商基础设施实现；仅由组合根导入，不改变纯 Provider 端口及其导出。"""

from .deepseek import DeepSeekChat, DeepSeekConfig
from .factory import CHAT_ADAPTER_MATRIX, ChatAdapterConfig, build_chat, supports_chat

__all__ = [
    "DeepSeekChat",
    "DeepSeekConfig",
    "CHAT_ADAPTER_MATRIX",
    "ChatAdapterConfig",
    "build_chat",
    "supports_chat",
]
