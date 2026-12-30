"""普通生成共用出站边界；仅处理 HTTP、配置校验、限额与固定错误。

复用 PinnedSender 公开构造器，禁止另建普通 Client 或改写其私有网络工厂。
应用用例先授权、预留预算并提交事务，再调用适配器；这里不持数据库事务、
不存正文/凭据、不重试、不结账。外发异常不证明未执行或未产生费用。
"""

from collections.abc import Callable
from contextlib import AbstractContextManager, closing
from dataclasses import dataclass, field
import json
import math
import time
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from app.modules.model_admin.transport import PinnedSender
from app.providers.chat import ChatResult
from app.providers.common import ErrorCode, ProviderError, check, public_url, text

MAX_RESPONSE_BYTES = 1024 * 1024


class Sender(Protocol):
    """测试注入须提供未预读响应，并保证单请求、阻塞硬截止和连接清理。

    注入是受信基础设施接口，不开放给 HTTP/环境配置；不能绕过生产的域名、
    公网 DNS 固定、原主机 TLS 校验、无代理、无重试和无重定向要求。
    """

    def __call__(
        self, request: httpx.Request, *, timeout: float
    ) -> AbstractContextManager[httpx.Response]: ...


@dataclass(frozen=True, slots=True)
class ConnectionConfig:
    """不可变连接快照；构造不解析 DNS、不读取环境、不产生网络请求。

    api_key 是已解密 str，只用于协议认证头，repr 隐藏不等于秘密容器；禁止
    日志化 asdict、请求头或完整异常上下文。域名允许名单来自受信控制面。
    """

    base_url: str = field(repr=False)
    model_id: str
    api_key: str = field(repr=False)
    timeout_seconds: float
    allowed_hosts: tuple[str, ...]

    def __post_init__(self) -> None:
        public_url(self.base_url)
        target = urlsplit(self.base_url)
        check(not target.query and "?" not in self.base_url and "#" not in self.base_url)
        check(isinstance(self.allowed_hosts, tuple) and bool(self.allowed_hosts))
        check(all(isinstance(host, str) and bool(host) for host in self.allowed_hosts))
        check(target.hostname in self.allowed_hosts)
        text(self.model_id, 200)
        check(isinstance(self.api_key, str) and 0 < len(self.api_key) <= 8192)
        check(all(33 <= ord(char) <= 126 for char in self.api_key))
        check(type(self.timeout_seconds) in (int, float))
        check(0 < self.timeout_seconds <= 60 and math.isfinite(self.timeout_seconds))


def sender_for(config: ConnectionConfig, sender: Sender | None) -> Sender:
    """只有 sender=None 才装配正式传输；构造本身不连接网络。"""
    return PinnedSender(config.allowed_hosts) if sender is None else sender


def send_json(
    config: ConnectionConfig,
    sender: Sender,
    suffix: str,
    body: dict[str, object],
    parser: Callable[[bytes], ChatResult],
    *,
    auth_headers: dict[str, str] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ChatResult:
    """一次 POST 的总截止与有界读取；parser 只返回冻结 ChatResult 白名单。

    iter_raw 累计整个响应（含被丢弃的推理链）最多 1 MiB，不信 Content-Length。
    只收 identity 编码以免解压膨胀；任何失败均关闭响应，正式 sender 另关连接。
    硬截止由 PinnedSender 中断阻塞 IO，本层同时检查响应头、分片和解析结束。
    """
    started = clock()

    def deadline() -> None:
        if clock() - started >= config.timeout_seconds:
            raise ProviderError(ErrorCode.TIMEOUT)

    try:
        outgoing = httpx.Request(
            "POST",
            config.base_url.rstrip("/") + suffix,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                **(
                    auth_headers
                    if auth_headers is not None
                    else {"Authorization": "Bearer " + config.api_key}
                ),
            },
            json=body,
        )
        deadline()
        remaining = config.timeout_seconds - (clock() - started)
        with sender(outgoing, timeout=remaining) as response, closing(response):
            deadline()
            _status(response.status_code)
            check(
                response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                == "application/json",
                result=True,
            )
            check(response.headers.get("content-encoding", "identity").lower() == "identity", result=True)
            raw = bytearray()
            for chunk in response.iter_raw():
                deadline()
                check(len(raw) + len(chunk) <= MAX_RESPONSE_BYTES, result=True)
                raw.extend(chunk)
            deadline()
            result = parser(bytes(raw))
            deadline()
            return result
    except ProviderError:
        raise
    except (httpx.TimeoutException, TimeoutError):
        raise ProviderError(ErrorCode.TIMEOUT) from None
    except (httpx.TransportError, OSError):
        raise ProviderError(ErrorCode.UNKNOWN_OUTCOME) from None
    except (ValueError, TypeError, RecursionError, UnicodeError, httpx.HTTPError):
        raise ProviderError(ErrorCode.INVALID_RESULT) from None


def _status(status: int) -> None:
    """错误响应正文、跳转目标及上游错误字符串不进入固定 ProviderError。"""
    if status == 200:
        return
    if status in (401, 403):
        raise ProviderError(ErrorCode.AUTHENTICATION)
    if status == 429:
        raise ProviderError(ErrorCode.RATE_LIMITED, retryable=True)
    if status in (408, 504):
        raise ProviderError(ErrorCode.TIMEOUT)
    if status in (400, 422):
        raise ProviderError(ErrorCode.INVALID_REQUEST)
    raise ProviderError(ErrorCode.UPSTREAM, retryable=500 <= status <= 599)


def usage_integer(value: object) -> int | None:
    """缺失/null 保持未知，整数零保留；拒绝 bool、浮点、负数和越界值。"""
    if value is None:
        return None
    check(type(value) is int and 0 <= value <= 10**12, result=True)
    assert isinstance(value, int)
    return value


def visible_text(value: object, *, fragment: bool = False) -> str:
    """正文须非空白、无 NUL、可编码 UTF-8；分块可含空白，最终拼接再校验。

    合法文本块可能只是换行，不能因网络/协议分块把有效答案误拒；空白片段仍
    必须是字符串，不能让对象、数组、NUL 或推理字段替代可见正文。
    """
    text(value, MAX_RESPONSE_BYTES, empty=fragment, result=True)
    assert isinstance(value, str)
    value.encode("utf-8")
    return value


def json_object(raw: bytes) -> dict[str, object]:
    """只接受 JSON 对象；额外拒绝 Python 默认允许的非标准 NaN/Infinity。"""

    def invalid_constant(value: str) -> object:
        raise ValueError("invalid JSON number")

    data: object = json.loads(raw.decode("utf-8"), parse_constant=invalid_constant)
    check(isinstance(data, dict), result=True)
    assert isinstance(data, dict)
    check(data.get("error") is None, result=True)
    return data


def usage_object(value: object) -> dict[str, object]:
    """usage 对象缺失保留空映射；不把畸形非对象静默视作已确认零用量。"""
    if value is None:
        return {}
    check(isinstance(value, dict), result=True)
    assert isinstance(value, dict)
    return value
