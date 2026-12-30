"""阶段二无持久化诊断：只发送固定合成提示，不保存或返回模型正文。

默认禁止网络。注入sender是受信任基础设施端口，必须保证单请求、不重试、
不重定向、不读取代理环境，并将DNS验证后的公网IP固定到连接，同时保留TLS
原始主机验证。普通httpx.Client不能满足此契约，不能直接作为生产sender。
同步解析器仅能在阻塞调用返回后检查总截止；注入方必须自行中断阻塞IO，
保证包含DNS/TLS/响应读取在内的60秒硬截止。正式实现见transport.PinnedSender。
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
import ipaddress
import json
import re
import time
from typing import Literal, Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

ProtocolName = Literal["openai_chat", "openai_responses", "anthropic_messages"]
CapField = Literal["max_tokens", "max_completion_tokens", "max_output_tokens"]


@dataclass(frozen=True)
class ProbeConfig:
    """base_url是主控制面精确allowlist验证后的API前缀（例如/v1）。

    按协议追加/chat/completions、/responses或/messages，不接受客户端任意路径。

    此处重复校验HTTPS和精确host集合，不接受localhost/非公网字面IP；DNS域名
    的全部地址解析与连接固定仍是sender职责。api_key只在请求内存使用且repr隐藏。
    """

    protocol: ProtocolName
    base_url: str = field(repr=False)
    model_id: str
    api_key: SecretStr = field(repr=False)
    max_output_tokens: int = 32
    output_limit_field: CapField | None = None
    timeout_seconds: float = 60
    allowed_hosts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProbeResult:
    """仅诊断白名单，error_code为固定值，不包含异常原文或供应商错误正文。

    observed_output_tpm仅是本次sample吞吐，不是厂商配额或持续容量估计。
    usage缺失保留None，不能用正文长度估算或把缺失误报为零。
    """

    status: Literal["success", "failed", "unsupported", "blocked"]
    error_code: str
    ttfb_ms: float | None = None
    ttft_ms: float | None = None
    total_ms: float = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    observed_output_tpm: float | None = None
    request_id: str | None = None
    throughput_basis: str = "sample_not_provider_quota"
    rate_limits: dict[str, str] = field(default_factory=dict)


class ProbeSender(Protocol):
    """受信任单请求端口。timeout为剩余总预算秒数，不是逐read可重置超时。

    返回streaming response上下文，退出必须关闭连接。测试使用MockTransport；
    生产实现必须遵守模块顶部网络契约，调用者不能将该端口暴露给普通API用户。
    """

    def __call__(
        self, request: httpx.Request, *, timeout: float
    ) -> AbstractContextManager[httpx.Response]: ...


class _Failure(Exception):
    pass


RATE_HEADERS = (
    frozenset(
        f"{prefix}{metric}-{suffix}"
        for prefix in ("x-ratelimit-", "anthropic-ratelimit-")
        for metric in ("limit", "remaining", "reset")
        for suffix in ("requests", "tokens", "input-tokens", "output-tokens")
    )
    | frozenset(
        f"anthropic-ratelimit-{metric}-{suffix}"
        for metric in ("requests", "tokens", "input-tokens", "output-tokens")
        for suffix in ("limit", "remaining", "reset")
    )
    | {"retry-after"}
)


def _request(config: ProbeConfig) -> httpx.Request:
    """严格验证诊断配置，凭据仅放协议头；URL不得含认证、查询参数或片段。"""
    url = urlsplit(config.base_url)
    host = url.hostname or ""
    if (
        url.scheme != "https"
        or url.port not in (None, 443)
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or "\\" in config.base_url
        or any(ord(c) < 33 for c in config.base_url)
        or host not in config.allowed_hosts
        or "." not in host
        or host.endswith((".localhost", ".local", ".internal"))
    ):
        raise _Failure("invalid_target")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise _Failure("invalid_target")
    if (
        type(config.max_output_tokens) is not int
        or not 32 <= config.max_output_tokens <= 256
        or not isinstance(config.model_id, str)
        or not config.model_id.strip()
        or len(config.model_id) > 200
        or not isinstance(config.api_key, SecretStr)
        or not config.api_key.get_secret_value()
        or any(ord(c) < 32 for c in config.api_key.get_secret_value())
    ):
        raise _Failure("invalid_config")
    caps = {
        "openai_chat": ("max_tokens", "max_completion_tokens"),
        "openai_responses": ("max_output_tokens",),
        "anthropic_messages": ("max_tokens",),
    }
    if config.protocol not in caps:
        raise _Failure("unsupported_protocol")
    cap = config.output_limit_field or caps[config.protocol][0]
    if cap not in caps[config.protocol]:
        raise _Failure("invalid_cap_field")
    body: dict[str, object] = {"model": config.model_id, "stream": True, cap: config.max_output_tokens}
    prompt = "Reply with the single word OK."
    headers = {"Accept": "text/event-stream", "Accept-Encoding": "identity"}
    if config.protocol == "openai_responses":
        body["input"] = prompt
    else:
        body["messages"] = [{"role": "user", "content": prompt}]
    if config.protocol == "openai_chat":
        body["stream_options"] = {"include_usage": True}
    if config.protocol == "anthropic_messages":
        headers.update({"x-api-key": config.api_key.get_secret_value(), "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + config.api_key.get_secret_value()
    suffix = {
        "openai_chat": "/chat/completions",
        "openai_responses": "/responses",
        "anthropic_messages": "/messages",
    }[config.protocol]
    return httpx.Request("POST", config.base_url.rstrip("/") + suffix, headers=headers, json=body)


def run_probe(
    config: ProbeConfig,
    *,
    sender: ProbeSender | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ProbeResult:
    """同步小样本诊断，最多一次sender调用，失败无重试，无数据库/认证依赖。

    TTFB定义为收到响应头；TTFT定义为首个可见正文delta完整事件到达。
    保留缺失usage；完整终止标记且有非空白正文才成功。所有缓冲有字节上限，
    在事件边界解析JSON，支持网络分片、CRLF与多data行，不保留生成正文。
    """
    start = clock()
    first = visible = None
    incoming = outgoing = None
    limits: dict[str, str] = {}

    def elapsed() -> float:
        return max(0.0, (clock() - start) * 1000)

    def deadline() -> None:
        if elapsed() >= config.timeout_seconds * 1000:
            raise _Failure("timeout")

    def result(status: Literal["success", "failed", "unsupported", "blocked"], code: str) -> ProbeResult:
        total = elapsed()
        return ProbeResult(
            status,
            code,
            first,
            visible,
            total,
            incoming,
            outgoing,
            outgoing * 60000 / total if outgoing is not None and total > 0 else None,
            rate_limits=limits,
        )

    def usage(data: object, input_key: str, output_key: str) -> None:
        nonlocal incoming, outgoing
        if isinstance(data, dict):
            i, o = data.get(input_key), data.get(output_key)
            if type(i) is int and i >= 0:
                incoming = i
            if type(o) is int and o >= 0:
                outgoing = o

    try:
        if type(config.timeout_seconds) not in (int, float) or not 0 < config.timeout_seconds <= 60:
            return result("failed", "invalid_timeout")
        request = _request(config)
        if sender is None:
            return result("blocked", "network_transport_unavailable")
        deadline()
        with sender(request, timeout=max(0.001, config.timeout_seconds - elapsed() / 1000)) as response:
            first = elapsed()
            deadline()
            for key, value in response.headers.items():
                # 不转发任意供应商文本；只允许短数字/时长或ISO reset时间格式。
                if (
                    key in RATE_HEADERS
                    and len(value) <= 80
                    and re.fullmatch(r"[0-9TtZz:.+ /,;smhd-]+", value)
                ):
                    limits[key] = value
            if response.status_code != 200:
                code = {401: "unauthorized", 403: "forbidden", 429: "rate_limited"}.get(
                    response.status_code, "http_error"
                )
                return result("failed", code)
            if response.headers.get("content-type", "").split(";")[0].strip() != "text/event-stream":
                return result("unsupported", "not_sse")
            if response.headers.get("content-encoding", "identity") != "identity":
                return result("unsupported", "encoded_stream")
            buffer = b""
            data_lines: list[str] = []
            total_bytes = 0
            for chunk in response.iter_raw():
                deadline()
                total_bytes += len(chunk)
                if total_bytes > 256 * 1024:
                    raise _Failure("stream_too_large")
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if len(line) > 16 * 1024:
                        raise _Failure("line_too_large")
                    line = line.removesuffix(b"\r")
                    text = line.decode("utf-8")
                    if text.startswith("data:"):
                        data_lines.append(text[5:].removeprefix(" "))
                    if text or not data_lines:
                        continue
                    payload = "\n".join(data_lines)
                    data_lines.clear()
                    terminal = False
                    body_text: object = None
                    if payload == "[DONE]" and config.protocol == "openai_chat":
                        terminal = True
                    else:
                        event = json.loads(payload)
                        if not isinstance(event, dict):
                            raise _Failure("invalid_event")
                        kind = event.get("type")
                        if "error" in event or kind in ("error", "response.failed", "response.incomplete"):
                            raise _Failure("provider_stream_error")
                        if config.protocol == "openai_chat":
                            usage(event.get("usage"), "prompt_tokens", "completion_tokens")
                            choices = event.get("choices", [])
                            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                                delta = choices[0].get("delta")
                                if isinstance(delta, dict):
                                    body_text = delta.get("content")
                        elif config.protocol == "openai_responses":
                            if kind == "response.output_text.delta":
                                body_text = event.get("delta")
                            if kind == "response.completed":
                                final = event.get("response")
                                if not isinstance(final, dict) or final.get("status") != "completed":
                                    raise _Failure("invalid_terminal")
                                usage(final.get("usage"), "input_tokens", "output_tokens")
                                terminal = True
                        else:
                            if kind == "message_start":
                                message = event.get("message")
                                if isinstance(message, dict):
                                    usage(message.get("usage"), "input_tokens", "output_tokens")
                            if kind == "message_delta":
                                usage(event.get("usage"), "input_tokens", "output_tokens")
                            delta = event.get("delta")
                            if (
                                kind == "content_block_delta"
                                and isinstance(delta, dict)
                                and delta.get("type") == "text_delta"
                            ):
                                body_text = delta.get("text")
                            terminal = kind == "message_stop"
                    if visible is None and isinstance(body_text, str) and body_text.strip():
                        visible = elapsed()
                    if terminal:
                        deadline()
                        return (
                            result("success", "completed")
                            if visible is not None
                            else result("unsupported", "no_visible_text")
                        )
                if len(buffer) > 16 * 1024:
                    raise _Failure("line_too_large")
            raise _Failure("incomplete_stream")
    except _Failure as exc:
        return result("failed", str(exc))
    except (httpx.TimeoutException, TimeoutError):
        return result("failed", "timeout")
    except (httpx.HTTPError, OSError):
        return result("failed", "transport_error")
    except (ValueError, TypeError, RecursionError, UnicodeError):
        return result("failed", "invalid_data")
