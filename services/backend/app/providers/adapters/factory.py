"""多协议普通文本生成工厂；能力由显式三元组决定，不由厂商品牌推断。

组合根提供已授权且已预留预算的不可变配置，不在这里选择默认厂商、型号、
价格或备用路由。这里只实现 ChatProvider.generate，不冒充 SSE/结构化/工具能力。
每次调用经同一有界传输产生至多一个 POST；轮询、幂等与费用核对由应用层负责。
"""

from dataclasses import dataclass
import time

from app.providers.chat import ChatProvider, ChatRequest, ChatResult
from app.providers.common import ErrorCode, ProviderError, check

from ._http import (
    ConnectionConfig,
    Sender,
    json_object,
    send_json,
    sender_for,
    usage_integer,
    usage_object,
    visible_text,
)

# 明确列出受支持的协议参数组合，不使用“vendor 存在就全支持”的笛卡尔积。
# 自定义服务也必须声明确切协议/字段并经域名授权；这不是替任意中转背书。
CHAT_ADAPTER_MATRIX: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("deepseek", "openai_chat", "max_tokens"),
        ("qwen", "openai_chat", "max_tokens"),
        ("qwen", "openai_chat", "max_completion_tokens"),
        ("minimax", "openai_chat", "max_tokens"),
        ("minimax", "openai_chat", "max_completion_tokens"),
        ("kimi", "openai_chat", "max_completion_tokens"),
        ("glm", "openai_chat", "max_tokens"),
        ("openai", "openai_chat", "max_tokens"),
        ("openai", "openai_chat", "max_completion_tokens"),
        ("custom", "openai_chat", "max_tokens"),
        ("custom", "openai_chat", "max_completion_tokens"),
        ("openai", "openai_responses", "max_output_tokens"),
        ("custom", "openai_responses", "max_output_tokens"),
        ("anthropic", "anthropic_messages", "max_tokens"),
        ("custom", "anthropic_messages", "max_tokens"),
    }
)

# 本实现只对应官方直接 Messages HTTP 协议，不对应 Bedrock/Vertex 请求封装。
# 固定版本经官方 versioning 文档核对；不发送此版本已移除的采样参数或 beta 头。
ANTHROPIC_VERSION = "2026-10-21"


def supports_chat(vendor: str, protocol: str, output_limit_field: str) -> bool:
    """纯函数、无 IO；只确认普通生成的实现组合，不保证具体账号/模型可用。

    不接受别名、大小写自动归一或未知字段回退；调用方必须校验持久快照三元组。
    不在本函数授予企业权限、域名权限、预算或某一具体模型的参数支持。
    """
    return (
        isinstance(vendor, str)
        and isinstance(protocol, str)
        and isinstance(output_limit_field, str)
        and (vendor, protocol, output_limit_field) in CHAT_ADAPTER_MATRIX
    )


@dataclass(frozen=True, slots=True)
class ChatAdapterConfig(ConnectionConfig):
    """公开工厂配置：五个连接字段后依次为 vendor/protocol/output_limit_field。

    api_key 继承 str 和 repr 隐藏；全部字段必填，无默认厂商/型号/协议版本切换。
    不支持组合在构造阶段拒绝，避免领取以后才发现并误发另一种协议。
    """

    vendor: str
    protocol: str
    output_limit_field: str

    def __post_init__(self) -> None:
        ConnectionConfig.__post_init__(self)
        if not supports_chat(self.vendor, self.protocol, self.output_limit_field):
            raise ProviderError(ErrorCode.UNSUPPORTED)


def build_chat(config: ChatAdapterConfig, sender: Sender | None = None) -> ChatProvider:
    """只装配、不请求、不探针；生产默认唯一正式 PinnedSender 出站路径。"""
    check(isinstance(config, ChatAdapterConfig))
    return _ChatAdapter(config, sender)


class _ChatAdapter:
    def __init__(self, config: ChatAdapterConfig, sender: Sender | None) -> None:
        self._config = config
        self._sender = sender_for(config, sender)

    def generate(self, request: ChatRequest) -> ChatResult:
        """仅普通生成；工具输入在出站前失败，绝不忽略输入角色后继续发送。"""
        check(isinstance(request, ChatRequest))
        if any(message.role == "tool" for message in request.messages):
            raise ProviderError(ErrorCode.UNSUPPORTED)
        config = self._config
        messages = [{"role": message.role, "content": message.content} for message in request.messages]
        body: dict[str, object] = {
            "model": config.model_id,
            "stream": False,
            config.output_limit_field: request.max_output_tokens,
        }
        if config.protocol == "openai_chat":
            body["messages"] = messages
            # 只有明确的 DeepSeek 请求关闭 thinking；其它厂商/新型号可能拒绝此参数。
            if config.vendor == "deepseek":
                body["thinking"] = {"type": "disabled"}
            return send_json(
                config, self._sender, "/chat/completions", body, _parse_chat, clock=time.monotonic
            )
        if config.protocol == "openai_responses":
            body.update({"input": messages, "store": False})
            # 全量显式上下文，不发送 previous_response_id/conversation、后台执行或工具。
            return send_json(config, self._sender, "/responses", body, _parse_responses, clock=time.monotonic)
        # 系统说明只能是开头连续的 system 消息；把中途 system 提前会改变语义，故拒绝。
        system: list[dict[str, str]] = []
        conversation: list[dict[str, str]] = []
        for message in messages:
            if message["role"] == "system":
                check(not conversation)
                system.append({"type": "text", "text": message["content"]})
            else:
                conversation.append(message)
        check(bool(conversation))
        body["messages"] = conversation
        if system:
            body["system"] = system
        return send_json(
            config,
            self._sender,
            "/messages",
            body,
            _parse_anthropic,
            auth_headers={"x-api-key": config.api_key, "anthropic-version": ANTHROPIC_VERSION},
            clock=time.monotonic,
        )


def _parse_chat(raw: bytes) -> ChatResult:
    """只取一个完整 assistant 正文；reasoning_content 不进入返回或后续请求。

    length/工具/过滤/未知终止拒绝，冻结 ChatResult 无法标记部分答案，不能伪装成功。
    """
    data = json_object(raw)
    choices = data.get("choices")
    check(isinstance(choices, list) and len(choices) == 1, result=True)
    assert isinstance(choices, list)
    choice = choices[0]
    check(isinstance(choice, dict), result=True)
    assert isinstance(choice, dict)
    check(choice.get("finish_reason") == "stop", result=True)
    message = choice.get("message")
    check(isinstance(message, dict), result=True)
    assert isinstance(message, dict)
    check(message.get("role") == "assistant", result=True)
    check(message.get("refusal") in (None, ""), result=True)
    check(
        all(message.get(key) in (None, []) for key in ("tool_calls", "function_call", "server_tool_calls")),
        result=True,
    )
    content = visible_text(message.get("content"))
    usage = usage_object(data.get("usage"))
    return ChatResult(
        content, usage_integer(usage.get("prompt_tokens")), usage_integer(usage.get("completion_tokens"))
    )


def _parse_responses(raw: bytes) -> ChatResult:
    """只接受 completed 的文本消息；遍历所有 output 项，不能跳过工具假装成功。

    reasoning 项可短暂存在于有界 JSON 解析内存，但不读取/返回其正文。拒绝工具、
    refusal、非文本块、未完成消息；不信 SDK 派生的顶层 output_text 便利字段。
    """
    data = json_object(raw)
    check(data.get("status") == "completed" and data.get("incomplete_details") is None, result=True)
    output = data.get("output")
    check(isinstance(output, list) and bool(output), result=True)
    assert isinstance(output, list)
    fragments: list[str] = []
    for item in output:
        check(isinstance(item, dict), result=True)
        assert isinstance(item, dict)
        if item.get("type") == "reasoning":
            continue
        check(
            item.get("type") == "message"
            and item.get("role") == "assistant"
            and item.get("status") == "completed",
            result=True,
        )
        content = item.get("content")
        check(isinstance(content, list) and bool(content), result=True)
        assert isinstance(content, list)
        for block in content:
            check(isinstance(block, dict), result=True)
            assert isinstance(block, dict)
            check(block.get("type") == "output_text", result=True)
            fragments.append(visible_text(block.get("text"), fragment=True))
    content_text = visible_text("".join(fragments))
    usage = usage_object(data.get("usage"))
    return ChatResult(
        content_text, usage_integer(usage.get("input_tokens")), usage_integer(usage.get("output_tokens"))
    )


def _parse_anthropic(raw: bytes) -> ChatResult:
    """Messages end_turn 才是本实现完整成功；不把 max_tokens/工具/暂停当终结。

    输入 token 总数包含普通输入、缓存创建、缓存读取，不能仅收 input_tokens。
    三项任一缺失/null 则总输入为 None；嵌套 cache_creation 是拆分项，不重复相加。
    """
    data = json_object(raw)
    check(
        data.get("type") == "message"
        and data.get("role") == "assistant"
        and data.get("stop_reason") == "end_turn",
        result=True,
    )
    blocks = data.get("content")
    check(isinstance(blocks, list) and bool(blocks), result=True)
    assert isinstance(blocks, list)
    fragments: list[str] = []
    for block in blocks:
        check(isinstance(block, dict), result=True)
        assert isinstance(block, dict)
        if block.get("type") in ("thinking", "redacted_thinking"):
            continue
        check(block.get("type") == "text", result=True)
        fragments.append(visible_text(block.get("text"), fragment=True))
    content_text = visible_text("".join(fragments))
    usage = usage_object(data.get("usage"))
    # 即使异常服务只回了文本，也不能默许服务端工具使用及其额外费用。
    tools = usage.get("server_tool_use")
    if tools is not None:
        check(isinstance(tools, dict), result=True)
        assert isinstance(tools, dict)
        check(all(type(value) is int and value == 0 for value in tools.values()), result=True)
    parts = [
        usage_integer(usage.get(key))
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    ]
    incoming = (
        sum(value for value in parts if value is not None)
        if all(value is not None for value in parts)
        else None
    )
    return ChatResult(content_text, usage_integer(incoming), usage_integer(usage.get("output_tokens")))
