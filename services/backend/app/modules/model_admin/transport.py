"""正式诊断传输：精确主机白名单、公网DNS固定、TLS原主机验证及单次总截止。

公开构造器仅接收允许域名，不接受普通Client、proxy、resolver或backend。
测试可替换模块私有工厂；HTTP控制面不可开放这些替换入口。每次调用独立池、
最多一条连接，不重试、不重定向、不复用连接，不读取代理/证书环境变量。
"""

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
import ipaddress
import math
from queue import Empty, Queue
import socket
import ssl
from threading import Event, Lock, Thread, Timer
import time
from typing import Any

import httpcore
import httpx

_clock: Callable[[], float] = time.monotonic
_backend_factory = httpcore.SyncBackend


def _resolve(host: str, port: int) -> list[str]:
    """仅解析地址，不接收请求/凭据；所有返回地址都必须通过公网校验。"""
    return list(
        dict.fromkeys(str(item[4][0]) for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    )


class _Deadline:
    def __init__(self, timeout: float):
        self.end = _clock() + timeout
        self.expired = Event()

    def remaining(self, passed: float | None = None) -> float:
        remaining = self.end - _clock()
        if self.expired.is_set() or remaining <= 0:
            raise httpcore.ReadTimeout("probe deadline")
        return min(remaining, passed) if passed is not None else remaining


class _Stream(httpcore.NetworkStream):
    """所有IO共享截止，不能把每个chunk的read当成新一轮60秒。

    watchdog额外中断socket，覆盖底层write可能分多次send并重置超时的情况。
    IO返回后再次检查截止，禁止超时结果被误认为成功。
    """

    def __init__(self, raw: httpcore.NetworkStream, deadline: _Deadline):
        self.raw, self.deadline = raw, deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        try:
            return self.raw.read(max_bytes, timeout=self.deadline.remaining(timeout))
        finally:
            # 定时器关闭连接可能表现为 EOF 或底层连接错误。先按明确截止判定，
            # 避免 Windows 定时精度差异将主动超时误记为供应商协议故障。
            self.deadline.remaining()

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.raw.write(buffer, timeout=self.deadline.remaining(timeout))
        self.deadline.remaining()

    def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore.NetworkStream:
        # host始终由httpcore原始URL传来；TCP虽然连接IP，SNI/证书仍验证原域名。
        if not ssl_context.check_hostname or ssl_context.verify_mode != ssl.CERT_REQUIRED:
            raise httpcore.ConnectError("TLS verification required")
        self.raw = self.raw.start_tls(
            ssl_context, server_hostname=server_hostname, timeout=self.deadline.remaining(timeout)
        )
        self.deadline.remaining()
        return self

    def get_extra_info(self, info: str) -> Any:
        return self.raw.get_extra_info(info)

    def close(self) -> None:
        self.raw.close()

    def abort(self) -> None:
        # close本身不保证中断另一线程正在进行的IO，先shutdown再close。
        sock = self.raw.get_extra_info("socket")
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.close()


class _PinnedBackend(httpcore.NetworkBackend):
    def __init__(self, hosts: frozenset[str], deadline: _Deadline):
        self.hosts, self.deadline = hosts, deadline
        self.backend = _backend_factory()
        self.streams: list[_Stream] = []
        self.lock = Lock()
        self.attempted = False
        self.aborted = False

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        if self.attempted or host not in self.hosts or port != 443 or local_address is not None:
            raise httpcore.ConnectError("network policy")
        self.attempted = True
        # daemon线程只持有host/port/queue/解析函数，不捕获self、请求或密钥。
        # 超时后不join等待；迟到结果只进入孤立queue，永远不会连接或发送请求。
        queue: Queue[list[str] | Exception] = Queue(maxsize=1)
        resolver = _resolve

        def resolve_only() -> None:
            try:
                queue.put(resolver(host, port))
            except Exception:
                queue.put(OSError("DNS unavailable"))

        Thread(target=resolve_only, daemon=True, name="probe-dns").start()
        try:
            addresses = queue.get(timeout=self.deadline.remaining(timeout))
        except Empty:
            raise httpcore.ConnectTimeout("DNS deadline") from None
        self.deadline.remaining()
        if isinstance(addresses, Exception) or not addresses:
            raise httpcore.ConnectError("DNS unavailable")
        for address in addresses:
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                raise httpcore.ConnectError("DNS address rejected") from None
            if (
                not ip.is_global
                or ip.is_multicast
                or ip.is_unspecified
                or (
                    isinstance(ip, ipaddress.IPv6Address)
                    and (ip.is_site_local or ip.ipv4_mapped or ip.sixtofour or ip.teredo)
                )
            ):
                raise httpcore.ConnectError("DNS address rejected")
        # 只尝试一个已检查的数字IP；不回退到域名，不尝试第二个地址。
        raw = self.backend.connect_tcp(
            addresses[0], port, timeout=self.deadline.remaining(timeout), socket_options=socket_options
        )
        stream = _Stream(raw, self.deadline)
        with self.lock:
            if self.aborted:
                stream.abort()
                raise httpcore.ConnectTimeout("probe deadline")
            self.streams.append(stream)
        try:
            self.deadline.remaining()
        except httpcore.TimeoutException:
            stream.abort()
            raise
        return stream

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("unix sockets forbidden")

    def abort(self) -> None:
        with self.lock:
            self.aborted = True
            streams = list(self.streams)
        for stream in streams:
            try:
                stream.abort()
            except OSError:
                pass


@contextmanager
def _mapped() -> Iterator[None]:
    """只暴露稳定错误类型，不携带底层异常/URL/供应商文本。"""
    try:
        yield
    except httpcore.TimeoutException:
        raise httpx.TimeoutException("probe timeout") from None
    except httpcore.NetworkError:
        raise httpx.ConnectError("probe connection failed") from None
    except httpcore.ProtocolError:
        raise httpx.ProtocolError("probe protocol error") from None


class _Body(httpx.SyncByteStream):
    def __init__(self, response: httpcore.Response):
        self.response = response

    def __iter__(self) -> Iterator[bytes]:
        with _mapped():
            yield from self.response.iter_stream()

    def close(self) -> None:
        self.response.close()


class _Transport(httpx.BaseTransport):
    def __init__(self, backend: _PinnedBackend, methods: frozenset[str]):
        self.backend = backend
        self.methods = methods
        self.used = False
        self.pool = httpcore.ConnectionPool(
            network_backend=backend,
            ssl_context=ssl.create_default_context(),
            max_connections=1,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            retries=0,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.used:
            raise httpx.ConnectError("single request only")
        self.used = True
        if (
            request.url.scheme != "https"
            or request.url.port not in (None, 443)
            or request.url.host not in self.backend.hosts
            or request.method not in self.methods
        ):
            raise httpx.ConnectError("network policy")
        # 不转发调用方extensions，防止sni_hostname/trace等覆盖安全连接参数。
        with _mapped():
            remaining = self.backend.deadline.remaining()
            response = self.pool.handle_request(
                httpcore.Request(
                    method=request.method,
                    url=httpcore.URL(
                        scheme=request.url.raw_scheme,
                        host=request.url.raw_host,
                        port=443,
                        target=request.url.raw_path,
                    ),
                    headers=request.headers.raw,
                    content=request.stream,
                    extensions={
                        "timeout": dict(connect=remaining, read=remaining, write=remaining, pool=remaining)
                    },
                )
            )
        return httpx.Response(response.status, headers=response.headers, stream=_Body(response))

    def close(self) -> None:
        self.pool.close()


class PinnedSender:
    """生产唯一正式sender；只有主控制面授权/确认/双开关后才调用。

    本类不读取密钥或live开关、不记录日志。每次调用独立资源，DNS/IP验证失败
    不回退。TLS由标准ssl证书校验和httpcore原域名SNI负责，无自定义证书绕过。
    """

    def __init__(self, allowed_hosts: tuple[str, ...], *, methods: tuple[str, ...] = ("POST",)):
        # 调用方按能力收窄方法；旧模型调用始终默认仅允许 POST。
        if not methods or not set(methods) <= {"GET", "POST", "PUT"}:
            raise ValueError("invalid outbound methods")
        self.methods = frozenset(methods)
        self.hosts = frozenset(allowed_hosts)

    @contextmanager
    def __call__(self, request: httpx.Request, *, timeout: float) -> Iterator[httpx.Response]:
        if not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise httpx.TimeoutException("invalid probe budget")
        host = request.url.host
        if (
            host not in self.hosts
            or request.method not in self.methods
            or "." not in host
            or host.endswith((".local", ".localhost", ".internal"))
            or request.url.scheme != "https"
            or request.url.port not in (None, 443)
            or request.url.username
            or request.url.password
            or request.url.fragment
        ):
            raise httpx.ConnectError("network policy")
        deadline = _Deadline(timeout)
        backend = _PinnedBackend(self.hosts, deadline)

        def expire() -> None:
            deadline.expired.set()
            backend.abort()

        timer = Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        try:
            transport = _Transport(backend, self.methods)
            with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
                response = client.send(request, stream=True, follow_redirects=False)
                try:
                    yield response
                finally:
                    response.close()
        finally:
            timer.cancel()
            backend.abort()
