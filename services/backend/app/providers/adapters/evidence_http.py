"""证据采集的受控 HTTP 边界：单次、限时、有界读取，无代理和跳转。

每类供应商使用独立的实例和主机名单。签名地址的查询参数只在内存传输，
异常只保留固定错误类型。可在测试中替换实例，HTTP 入参不能控制传输配置。
"""

from dataclasses import dataclass, field
from ipaddress import ip_address
import re
from urllib.parse import urlsplit

import httpx

from app.modules.model_admin.transport import PinnedSender
from app.providers.common import ErrorCode, ProviderError


_HOST = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def safe_host(host: str) -> bool:
    """配置项只接受规范域名；是否为公网还需由固定 DNS 传输检查。"""
    if not _HOST.fullmatch(host) or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        ip_address(host)
    except ValueError:
        return True
    return False


@dataclass(frozen=True, slots=True)
class EvidenceResponse:
    body: bytes = field(repr=False)
    media_type: str


class EvidenceHttp:
    def __init__(self, allowed_hosts: tuple[str, ...], *, timeout_limit: int = 10):
        # 运营只能缩短适配器本身的超时，不能借此延长占用或绕过协议内上限。
        if type(timeout_limit) is not int or not 1 <= timeout_limit <= 10:
            raise ProviderError(ErrorCode.NOT_CONFIGURED)
        self._timeout_limit = timeout_limit
        self.hosts = frozenset(host for host in allowed_hosts if safe_host(host))
        self._sender = PinnedSender(tuple(self.hosts), methods=("GET", "POST", "PUT"))

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: object = None,
        body: bytes | None = None,
        timeout: float = 10,
        max_bytes: int,
        media_types: tuple[str, ...] = (),
    ) -> EvidenceResponse:
        """仅返回受限原始字节；拒绝重定向及压缩响应，防止解压前的保留量失真。"""
        try:
            parts = urlsplit(url)
            if (
                len(url) > 8192
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
                or "\\" in url
                or "#" in url
                or parts.scheme != "https"
                or parts.hostname not in self.hosts
                or parts.netloc.lower() not in {parts.hostname, f"{parts.hostname}:443"}
                or not 0 <= max_bytes <= 32 * 1024 * 1024
                or (json_body is not None and body is not None)
            ):
                raise ProviderError(ErrorCode.INVALID_REQUEST)
            outbound = httpx.Headers(headers)
            outbound["Accept-Encoding"] = "identity"
            request = httpx.Request(method, url, headers=outbound, json=json_body, content=body)
            with self._sender(request, timeout=min(timeout, self._timeout_limit)) as response:
                status = response.status_code
                if status in (401, 403):
                    raise ProviderError(ErrorCode.AUTHENTICATION)
                if status == 429:
                    raise ProviderError(ErrorCode.RATE_LIMITED)
                if not 200 <= status < 300:
                    raise ProviderError(ErrorCode.UPSTREAM)
                mime = response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
                encoding = response.headers.get("content-encoding", "identity").lower().strip()
                raw_len = response.headers.get("content-length")
                if (
                    encoding not in ("", "identity")
                    or (media_types and mime not in media_types)
                    or (
                        raw_len is not None
                        and (
                            not raw_len.isascii()
                            or not raw_len.isdecimal()
                            or len(raw_len) > 12
                            or int(raw_len) > max_bytes
                        )
                    )
                ):
                    raise ProviderError(ErrorCode.INVALID_RESULT)
                data = bytearray()
                for chunk in response.iter_raw() if not response.is_stream_consumed else (response.content,):
                    if len(data) + len(chunk) > max_bytes:
                        raise ProviderError(ErrorCode.INVALID_RESULT)
                    data.extend(chunk)
                return EvidenceResponse(bytes(data), mime)
        except httpx.TimeoutException:
            raise ProviderError(ErrorCode.TIMEOUT) from None
        except (httpx.HTTPError, OSError):
            raise ProviderError(ErrorCode.UPSTREAM) from None
        except (TypeError, ValueError):
            raise ProviderError(ErrorCode.INVALID_REQUEST) from None
