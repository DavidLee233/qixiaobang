"""多协议流式文本端口；只转换协议，不授权、不结账、不重试或切换厂商。

组合根先 require('streaming') 并完成权限/预算预留，随后传入不可变配置。
delta 是尚未确认成功的可见片段；仅完整终结、全文和用量校验且连接关闭后
才发出一个 completed。消费者必须在取消/异常时 close 迭代器，及时释放连接；
关闭不证明上游未计费。在另一线程阻塞读取时不得并发调用 generator.close，
该读取仍由正式 PinnedSender 的总截止中断，业务取消需协作停止消费。

协议依据（只查资料，未调用真实服务）：
https://developers.openai.com/api/docs/guides/streaming-responses
https://developers.openai.com/api/reference/resources/responses/streaming-events
https://platform.claude.com/docs/en/build-with-claude/streaming
不支持工具、refusal、未完整终结或新事件隐式回退；reasoning 从不成为输出。
"""

from collections.abc import Callable, Iterator
from contextlib import closing
import json
import time

import httpx

from app.providers.chat import ChatRequest, ChatResult, ChatStreamEvent, StreamingChatProvider
from app.providers.common import ErrorCode, ProviderError, check

from ._http import (
    MAX_RESPONSE_BYTES,
    Sender,
    _status,
    sender_for,
    usage_integer,
    usage_object,
    visible_text,
)
from .factory import ANTHROPIC_VERSION, ChatAdapterConfig, _parse_responses, build_chat


def build_streaming_chat(config: ChatAdapterConfig, sender: Sender | None = None) -> StreamingChatProvider:
    """只装配；沿用工厂三元组矩阵、域名控制、唯一正式 PinnedSender 及合成注入。

    不扩展配置能力、不探测网络。模型是否支持流式仍由上层能力声明和运营验证。
    generate 委托普通工厂；stream 每次只发送一次 POST，绝不降级为 generate。
    """
    check(isinstance(config, ChatAdapterConfig))
    return _StreamingAdapter(config, sender)


def _object(value: object) -> dict[str, object]:
    check(isinstance(value, dict), result=True)
    assert isinstance(value, dict)
    return value


def _index(value: object) -> int:
    check(type(value) is int and 0 <= value <= 1024, result=True)
    assert isinstance(value, int)
    return value


def _event(payload: str) -> dict[str, object]:
    """拒绝重复 JSON 键和非标准数值，避免两个 usage/status 被后值静默覆盖。"""

    def pairs(values: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in values:
            check(key not in result, result=True)
            result[key] = value
        return result

    def constant(value: str) -> object:
        raise ProviderError(ErrorCode.INVALID_RESULT)

    data = _object(json.loads(payload, object_pairs_hook=pairs, parse_constant=constant))
    check(data.get("error") is None, result=True)
    return data


def _sse(response: httpx.Response, deadline: Callable[[], None]) -> Iterator[tuple[str, str]]:
    """有界 SSE 分帧；按完整行解码 UTF-8，支持跨块字符、CR/LF/CRLF、多 data。

    不使用 iter_lines 的无界缓冲，不信 Content-Length。全响应最多 1 MiB，
    单行/事件最多 64 KiB；EOF 有未结束事件即拒绝，不能补空行制造终结。
    注释/心跳也计入总上限；id/retry 不触发重连。名字重复或未知字段拒绝。
    """
    line = bytearray()
    data: list[str] = []
    name = ""
    event_bytes = total = 0
    after_cr = False
    for chunk in response.iter_raw():
        deadline()
        total += len(chunk)
        check(total <= MAX_RESPONSE_BYTES, result=True)
        for byte in chunk:
            if after_cr and byte == 10:
                after_cr = False
                continue
            after_cr = byte == 13
            if byte not in (10, 13):
                line.append(byte)
                check(len(line) <= 65536, result=True)
                continue
            decoded = line.decode("utf-8")
            line.clear()
            if not decoded:
                if data:
                    yield name, "\n".join(data)
                name, data, event_bytes = "", [], 0
                continue
            if decoded.startswith(":"):
                continue
            key, _, value = decoded.partition(":")
            value = value.removeprefix(" ")
            event_bytes += len(decoded.encode("utf-8"))
            check(event_bytes <= 65536, result=True)
            if key == "data":
                data.append(value)
            elif key == "event":
                check(not name, result=True)
                name = value
            else:
                check(key in {"id", "retry"}, result=True)
    deadline()
    check(not line and not data and not name, result=True)


class _State:
    """调用级状态，不跨请求缓存正文或用量；所有协议终结后禁止额外数据事件。"""

    def __init__(self) -> None:
        self.done = False
        self.parts: list[str] = []
        self.characters = 0
        self.incoming: int | None = None
        self.outgoing: int | None = None

    def append(self, value: object) -> str:
        fragment = visible_text(value, fragment=True)
        check(len(fragment) <= 65536, result=True)
        self.characters += len(fragment)
        check(self.characters <= MAX_RESPONSE_BYTES, result=True)
        self.parts.append(fragment)
        return fragment

    def result(self) -> ChatResult:
        check(self.done, result=True)
        return ChatResult(visible_text("".join(self.parts)), self.incoming, self.outgoing)

    def feed(self, name: str, payload: str) -> str:
        raise NotImplementedError


class _ChatState(_State):
    def __init__(self) -> None:
        super().__init__()
        self.finished = self.used = False

    def feed(self, name: str, payload: str) -> str:
        check(not self.done and name in ("", "message"), result=True)
        if payload == "[DONE]":
            check(self.finished, result=True)
            self.done = True
            return ""
        data = _event(payload)
        choices = data.get("choices")
        check(isinstance(choices, list), result=True)
        usage = data.get("usage")
        if usage is not None:
            # include_usage 的专门空 choices 块位于 stop 后且只能出现一次。
            check(self.finished and not self.used and choices == [], result=True)
            self.used = True
            values = usage_object(usage)
            self.incoming = usage_integer(values.get("prompt_tokens"))
            self.outgoing = usage_integer(values.get("completion_tokens"))
            return ""
        check(not self.finished and isinstance(choices, list) and len(choices) == 1, result=True)
        assert isinstance(choices, list)
        choice = _object(choices[0])
        check(type(choice.get("index")) is int and choice["index"] == 0, result=True)
        delta = _object(choice.get("delta"))
        check(delta.get("role") in (None, "assistant"), result=True)
        check(delta.get("refusal") in (None, ""), result=True)
        for key in ("tool_calls", "function_call", "server_tool_calls"):
            check(delta.get(key) in (None, []), result=True)
        finish = choice.get("finish_reason")
        check(finish in (None, "stop"), result=True)
        self.finished = finish == "stop"
        # reasoning_content 等字段不复制到任何公开事件或结果。
        return self.append(delta["content"]) if delta.get("content") is not None else ""


class _ResponsesState(_State):
    """Responses 要求序列严格递增、消息/文本块配对、最终快照与增量全文相同。"""

    def __init__(self) -> None:
        super().__init__()
        self.sequence = -1
        self.started = False
        self.items: dict[int, tuple[str, str]] = {}
        self.closed: set[int] = set()
        self.blocks: dict[tuple[int, int], list[str]] = {}
        self.text_done: set[tuple[int, int]] = set()
        self.block_done: set[tuple[int, int]] = set()

    def feed(self, name: str, payload: str) -> str:
        check(not self.done, result=True)
        data = _event(payload)
        kind = data.get("type")
        check(isinstance(kind, str) and name in ("", kind), result=True)
        number = data.get("sequence_number")
        check(type(number) is int and number == self.sequence + 1, result=True)
        assert isinstance(number, int)
        self.sequence = number
        if kind == "response.created":
            check(not self.started, result=True)
            response = _object(data.get("response"))
            check(response.get("status") in ("queued", "in_progress"), result=True)
            self.started = True
            return ""
        check(self.started, result=True)
        if kind == "response.in_progress":
            check(_object(data.get("response")).get("status") == "in_progress", result=True)
            return ""
        if kind == "response.completed":
            check(bool(self.items) and set(self.items) == self.closed, result=True)
            check(set(self.blocks) == self.block_done == self.text_done, result=True)
            response = _object(data.get("response"))
            outputs = response.get("output")
            check(isinstance(outputs, list) and len(outputs) == len(self.items), result=True)
            assert isinstance(outputs, list)
            for index, item in enumerate(outputs):
                final_item = _object(item)
                check((final_item.get("type"), final_item.get("id")) == self.items[index], result=True)
            parsed = _parse_responses(json.dumps(response).encode("utf-8"))
            check(parsed.text == "".join(self.parts), result=True)
            # 最终用量只读取一次，缺失为未知，不从 delta 估计。
            self.incoming, self.outgoing = parsed.input_tokens, parsed.output_tokens
            self.done = True
            return ""
        output = _index(data.get("output_index"))
        if kind == "response.output_item.added":
            item = _object(data.get("item"))
            tag, identity = item.get("type"), item.get("id")
            check(output == len(self.items) and output not in self.items, result=True)
            check(set(self.items) == self.closed, result=True)
            check(
                tag in ("message", "reasoning") and isinstance(identity, str) and bool(identity), result=True
            )
            assert isinstance(tag, str) and isinstance(identity, str)
            check(identity not in {value[1] for value in self.items.values()}, result=True)
            if tag == "message":
                check(
                    item.get("role") == "assistant"
                    and item.get("content") == []
                    and item.get("status") == "in_progress",
                    result=True,
                )
            self.items[output] = (tag, identity)
            return ""
        check(output in self.items and output not in self.closed, result=True)
        tag, identity = self.items[output]
        if kind == "response.output_item.done":
            item = _object(data.get("item"))
            check(item.get("type") == tag and item.get("id") == identity, result=True)
            if tag == "message":
                check(item.get("status") == "completed" and item.get("role") == "assistant", result=True)
                contents = item.get("content")
                check(isinstance(contents, list), result=True)
                assert isinstance(contents, list)
                keys = sorted(key for key in self.blocks if key[0] == output)
                check(len(contents) == len(keys) and bool(keys), result=True)
                for key, content in zip(keys, contents, strict=True):
                    block = _object(content)
                    check(key in self.block_done and block.get("type") == "output_text", result=True)
                    check(block.get("text") == "".join(self.blocks[key]), result=True)
            self.closed.add(output)
            return ""
        check(data.get("item_id") == identity, result=True)
        if tag == "reasoning":
            # 明确白名单而非跳过任意未知事件；不读取或输出推理内容。
            check(
                kind
                in {
                    "response.reasoning_summary_part.added",
                    "response.reasoning_summary_part.done",
                    "response.reasoning_summary_text.delta",
                    "response.reasoning_summary_text.done",
                    "response.reasoning_text.delta",
                    "response.reasoning_text.done",
                },
                result=True,
            )
            return ""
        content_index = _index(data.get("content_index"))
        key = output, content_index
        if kind == "response.content_part.added":
            part = _object(data.get("part"))
            check(part.get("type") == "output_text" and part.get("text") == "", result=True)
            check(
                key not in self.blocks and content_index == sum(k[0] == output for k in self.blocks),
                result=True,
            )
            check(all(k in self.block_done for k in self.blocks if k[0] == output), result=True)
            self.blocks[key] = []
            return ""
        check(key in self.blocks and key not in self.block_done, result=True)
        if kind == "response.output_text.delta":
            check(key not in self.text_done, result=True)
            delta = self.append(data.get("delta"))
            self.blocks[key].append(delta)
            return delta
        if kind == "response.output_text.done":
            check(key not in self.text_done and data.get("text") == "".join(self.blocks[key]), result=True)
            self.text_done.add(key)
            return ""
        check(kind == "response.content_part.done" and key in self.text_done, result=True)
        part = _object(data.get("part"))
        check(
            part.get("type") == "output_text" and part.get("text") == "".join(self.blocks[key]), result=True
        )
        self.block_done.add(key)
        return ""


class _AnthropicState(_State):
    """Messages 块生命周期与 end_turn/message_stop；缓存 token 不重算、不伪造零。

    message_delta 用量为累计值，允许多次但禁止回退；只有 start 的输出值是
    初始值，缺少最终 delta.output_tokens 时仍为未知。服务端工具费用显式拒绝。
    """

    def __init__(self) -> None:
        super().__init__()
        self.started = self.finished = False
        self.blocks: list[str] = []
        self.active: int | None = None
        self.last_output: int | None = None

    def feed(self, name: str, payload: str) -> str:
        check(not self.done, result=True)
        data = _event(payload)
        kind = data.get("type")
        check(isinstance(kind, str) and name in ("", kind), result=True)
        if kind == "ping":
            return ""
        if kind == "message_start":
            check(not self.started, result=True)
            msg = _object(data.get("message"))
            check(msg.get("type") == "message" and msg.get("role") == "assistant", result=True)
            check(msg.get("content") == [] and msg.get("stop_reason") is None, result=True)
            usage = self.usage(msg.get("usage"))
            inputs = [
                usage_integer(usage.get(k))
                for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
            ]
            self.incoming = (
                usage_integer(sum(v for v in inputs if v is not None))
                if all(v is not None for v in inputs)
                else None
            )
            self.last_output = usage_integer(usage.get("output_tokens"))
            self.started = True
            return ""
        check(self.started, result=True)
        if kind == "message_stop":
            check(self.finished and self.active is None, result=True)
            self.done = True
            return ""
        check(not self.finished, result=True)
        if kind == "message_delta":
            check(self.active is None, result=True)
            delta = _object(data.get("delta"))
            reason = delta.get("stop_reason")
            check(reason in (None, "end_turn"), result=True)
            usage = self.usage(data.get("usage"))
            value = usage_integer(usage.get("output_tokens"))
            if value is not None:
                check(self.last_output is None or value >= self.last_output, result=True)
                self.last_output = value
            if reason == "end_turn":
                self.finished = True
                self.outgoing = value
            return ""
        index = _index(data.get("index"))
        if kind == "content_block_start":
            check(self.active is None and index == len(self.blocks), result=True)
            block = _object(data.get("content_block"))
            tag = block.get("type")
            check(tag in ("text", "thinking", "redacted_thinking"), result=True)
            assert isinstance(tag, str)
            self.active = index
            self.blocks.append(tag)
            return self.append(block.get("text")) if tag == "text" else ""
        check(self.active == index, result=True)
        if kind == "content_block_stop":
            check(data.get("incomplete") in (None, False), result=True)
            self.active = None
            return ""
        check(kind == "content_block_delta", result=True)
        delta = _object(data.get("delta"))
        if self.blocks[index] == "text":
            check(delta.get("type") == "text_delta", result=True)
            return self.append(delta.get("text"))
        check(delta.get("type") in ("thinking_delta", "signature_delta"), result=True)
        return ""

    @staticmethod
    def usage(value: object) -> dict[str, object]:
        usage = usage_object(value)
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        ):
            usage_integer(usage.get(key))
        tools = usage.get("server_tool_use")
        if tools is not None:
            check(all(type(v) is int and v == 0 for v in _object(tools).values()), result=True)
        return usage


class _StreamingAdapter:
    def __init__(self, config: ChatAdapterConfig, sender: Sender | None) -> None:
        self._config = config
        self._sender = sender_for(config, sender)

    def generate(self, request: ChatRequest) -> ChatResult:
        return build_chat(self._config, self._sender).generate(request)

    def _request(self, request: ChatRequest) -> httpx.Request:
        """保持普通工厂请求语义；工具角色与中途系统消息出站前拒绝。"""
        check(isinstance(request, ChatRequest))
        if any(m.role == "tool" for m in request.messages):
            raise ProviderError(ErrorCode.UNSUPPORTED)
        c = self._config
        messages = [{"role": m.role, "content": m.content} for m in request.messages]
        body: dict[str, object] = {
            "model": c.model_id,
            "stream": True,
            c.output_limit_field: request.max_output_tokens,
        }
        headers = {"Accept": "text/event-stream", "Accept-Encoding": "identity"}
        if c.protocol == "anthropic_messages":
            headers.update({"x-api-key": c.api_key, "anthropic-version": ANTHROPIC_VERSION})
            system: list[dict[str, str]] = []
            conversation: list[dict[str, str]] = []
            for m in messages:
                if m["role"] == "system":
                    check(not conversation)
                    system.append({"type": "text", "text": m["content"]})
                else:
                    conversation.append(m)
            check(bool(conversation))
            body["messages"] = conversation
            if system:
                body["system"] = system
            suffix = "/messages"
        else:
            headers["Authorization"] = "Bearer " + c.api_key
            if c.protocol == "openai_responses":
                body.update({"input": messages, "store": False})
                suffix = "/responses"
            else:
                body.update({"messages": messages, "stream_options": {"include_usage": True}})
                if c.vendor == "deepseek":
                    body["thinking"] = {"type": "disabled"}
                suffix = "/chat/completions"
        return httpx.Request("POST", c.base_url.rstrip("/") + suffix, headers=headers, json=body)

    def stream(self, request: ChatRequest) -> Iterator[ChatStreamEvent]:
        """总截止覆盖消费停顿；finally 随迭代器 close 退出发送器并关闭响应。

        异常只映射固定错误，正文与 key 不进入日志/异常；未终结 EOF、解析错误、
        工具和不完整输出一律无 completed。EOF 后才确认成功，可发现重复终结。
        """
        started = time.monotonic()

        def deadline() -> None:
            if time.monotonic() - started >= self._config.timeout_seconds:
                raise ProviderError(ErrorCode.TIMEOUT)

        try:
            outgoing = self._request(request)
            state: _State = {
                "openai_chat": _ChatState,
                "openai_responses": _ResponsesState,
                "anthropic_messages": _AnthropicState,
            }[self._config.protocol]()
            deadline()
            remaining = self._config.timeout_seconds - (time.monotonic() - started)
            with self._sender(outgoing, timeout=remaining) as response, closing(response):
                deadline()
                _status(response.status_code)
                check(
                    response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    == "text/event-stream",
                    result=True,
                )
                check(response.headers.get("content-encoding", "identity").lower() == "identity", result=True)
                for name, payload in _sse(response, deadline):
                    deadline()
                    delta = state.feed(name, payload)
                    if delta:
                        yield ChatStreamEvent("delta", delta=delta)
                result = state.result()
                deadline()
            deadline()
            yield ChatStreamEvent("completed", result=result)
        except ProviderError:
            raise
        except (httpx.TimeoutException, TimeoutError):
            raise ProviderError(ErrorCode.TIMEOUT) from None
        except (httpx.TransportError, OSError):
            raise ProviderError(ErrorCode.UNKNOWN_OUTCOME) from None
        except (ValueError, TypeError, RecursionError, UnicodeError, httpx.HTTPError):
            raise ProviderError(ErrorCode.INVALID_RESULT) from None
