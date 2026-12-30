"""DeepSeek 旧 API 兼容入口；共用多协议适配器的安全传输与 Chat 解析。

保留 DeepSeekConfig 五字段及 DeepSeekChat(config, sender=None).generate(request)。
不修改纯 Provider 契约，不读取环境或数据库；业务授权/预算/幂等由上层负责。
仅发送一次普通生成，不重试、不持久化推理，不承担费用结算或轮询接口。
"""

from dataclasses import dataclass
import time

from app.providers.chat import ChatRequest, ChatResult
from app.providers.common import ErrorCode, ProviderError, check

from ._http import ConnectionConfig, Sender, send_json, sender_for
from .factory import _parse_chat


@dataclass(frozen=True, slots=True)
class DeepSeekConfig(ConnectionConfig):
    """不可变服务器快照；api_key: str 隐藏 repr，连接限制继承共用校验。

    base_url/model_id/api_key/timeout_seconds/allowed_hosts 全部必填，无硬编码
    模型或价格。Key 仅在内存中用于 Bearer 头，禁止记录 asdict 或原始请求。
    """


class DeepSeekChat:
    """旧公开构造器只复用正式 PinnedSender，不绕出站边界或执行网络探针。"""

    def __init__(self, config: DeepSeekConfig, sender: Sender | None = None) -> None:
        check(isinstance(config, DeepSeekConfig))
        self._config = config
        self._sender = sender_for(config, sender)

    def generate(self, request: ChatRequest) -> ChatResult:
        """显式输出上限、关闭 thinking；仅完整文本成功，截断/工具均拒绝。"""
        check(isinstance(request, ChatRequest))
        if any(message.role == "tool" for message in request.messages):
            raise ProviderError(ErrorCode.UNSUPPORTED)
        return send_json(
            self._config,
            self._sender,
            "/chat/completions",
            {
                "model": self._config.model_id,
                "messages": [{"role": m.role, "content": m.content} for m in request.messages],
                "stream": False,
                "max_tokens": request.max_output_tokens,
                "thinking": {"type": "disabled"},
            },
            _parse_chat,
            clock=time.monotonic,
        )
