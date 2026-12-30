"""公开检索和读取的协议适配；调用方先做授权、查询降敏和预算检查。

每次调用至多执行一次外部请求，不持有数据库事务、不自动重试或跨厂商转发。
适配器不保存正文、创建可信证据或结算；来源分级及失败后的降级由用例决定。
"""

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit

from ..common import ErrorCode, ProviderError, check, public_url
from ..retrieval import SearchHit, SearchRequest, SearchResult, WebFetchRequest, WebFetchResult
from .evidence_http import EvidenceHttp, safe_host


_BOCHA_HOST = "api.bocha.cn"
_SEARCH_MEDIA = ("application/json",)
_PAGE_MEDIA = ("text/plain", "text/html")
_SEARCH_BYTES = 512 * 1024
_PAGE_BYTES = 1024 * 1024
_SNIPPET_BYTES = 8192
_BOCHA_ZONE = timezone(timedelta(hours=8))


def _request_text(
    http: EvidenceHttp,
    method: str,
    url: str,
    *,
    max_bytes: int,
    media_types: tuple[str, ...],
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
) -> tuple[bytes, str, str]:
    """连接、无重定向和读流限额由 EvidenceHttp 执行，此处再验证交付结果。"""
    try:
        response = http.request(
            method,
            url,
            max_bytes=max_bytes,
            media_types=media_types,
            headers=headers,
            json_body=json_body,
            timeout=8,
        )
    except ProviderError as error:
        raise ProviderError(error.code, retryable=error.retryable, request_id=error.request_id) from None
    except TimeoutError:
        raise ProviderError(ErrorCode.TIMEOUT) from None
    except OSError:
        # 搜索 POST 断线时可能已经被计费，不能当作安全的重试信号。
        code = ErrorCode.UNKNOWN_OUTCOME if method == "POST" else ErrorCode.UPSTREAM
        raise ProviderError(code, retryable=method == "GET") from None

    body, media_type = response.body, response.media_type
    check(isinstance(body, bytes) and len(body) <= max_bytes, result=True)
    # 当前传输仅返回基本 MIME，实际编码以严格解码为准；拒绝 NUL（包括无 BOM 的常见 UTF-16）。
    check(b"\x00" not in body, result=True)
    check(isinstance(media_type, str), result=True)
    media, *parameters = media_type.lower().split(";")
    media = media.strip()
    check(media in media_types, result=True)
    for parameter in parameters:
        name, _, value = parameter.partition("=")
        if name.strip() == "charset":
            check(value.strip().strip('"') in {"utf-8", "utf8"}, result=True)
    try:
        return body, media, body.decode("utf-8-sig")
    except UnicodeError:
        raise ProviderError(ErrorCode.INVALID_RESULT) from None


def _is_public_host(host: str) -> bool:
    # 与传输允许的规范域名一致；公网 DNS 和实际连接仍须由传输层检查。
    return safe_host(host) and host != "home.arpa" and not host.endswith(".home.arpa")


def _public_parts(url: str) -> SplitResult:
    """仅接受明确的 HTTPS authority；不把编码、后缀或别名匹配当作授权。"""
    public_url(url)
    parts = urlsplit(url)
    host = parts.hostname or ""
    check(not any(char.isspace() for char in url) and "#" not in url)
    check(_is_public_host(host))
    check(parts.netloc.lower() in (host, f"{host}:443"))
    return parts


_HIDDEN_TAGS = frozenset(
    "head script style nav menu form noscript template iframe object svg math audio video canvas select textarea button".split()
)
_BLOCK_TAGS = frozenset(
    "address article aside blockquote body br dd div dl dt figcaption footer h1 h2 h3 h4 h5 h6 header hr "
    "li main ol p pre section table tbody td th tr ul".split()
)


class _VisibleText(HTMLParser):
    """只解析字符和标签，忽略属性、子资源及指定子树，绝不构建浏览器 DOM。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self._hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN_TAGS:
            self._hidden.append(tag)
            self.chunks.append(" ")
        elif not self._hidden and tag in _BLOCK_TAGS:
            self.chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden:
            # 不用无关的闭合标签退出隐藏区域；畸形 HTML 宁可少取正文。
            if self._hidden[-1] == tag:
                self._hidden.pop()
        elif tag in _BLOCK_TAGS:
            self.chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.chunks.append(data)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # HTML 的非空元素不能用 /> 闭合；畸形脚本、表单等仍须隐藏至真正的结束标签。
        if tag in _HIDDEN_TAGS and tag not in {"svg", "math"}:
            self.handle_starttag(tag, attrs)
        else:
            super().handle_startendtag(tag, attrs)


def _bounded_text(value: str, max_bytes: int, *, html: bool = False) -> str:
    if html:
        parser = _VisibleText()
        try:
            parser.feed(value)
            parser.close()
        except (AssertionError, ValueError):
            raise ProviderError(ErrorCode.INVALID_RESULT) from None
        value = "".join(parser.chunks)

    # JSON 可以携带孤立代理码位。先按严格 UTF-8 编码，再只截掉尾部不完整字符。
    clean = " ".join(value.replace("\x00", " ").split())
    try:
        encoded = clean.encode("utf-8")
    except UnicodeError:
        raise ProviderError(ErrorCode.INVALID_RESULT) from None
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip()


def _bocha_pages(envelope: dict[str, Any]) -> object:
    """校验业务状态和结果结构；不返回厂商消息、关联号、图片或视频。"""
    status = envelope.get("code")
    if isinstance(status, str) and re.fullmatch(r"[0-9]{3}", status):
        status = int(status)
    if type(status) is not int or not 100 <= status <= 599:
        raise ProviderError(ErrorCode.INVALID_RESULT)
    if status != 200:
        code = {
            400: ErrorCode.INVALID_REQUEST,
            401: ErrorCode.AUTHENTICATION,
            403: ErrorCode.AUTHENTICATION,
            408: ErrorCode.TIMEOUT,
            429: ErrorCode.RATE_LIMITED,
            504: ErrorCode.TIMEOUT,
        }.get(status, ErrorCode.UPSTREAM)
        raise ProviderError(code, retryable=status == 429 or (500 <= status < 600 and status != 504))
    data = envelope.get("data")
    if not isinstance(data, dict):
        raise ProviderError(ErrorCode.INVALID_RESULT)
    pages = data.get("webPages")
    if not isinstance(pages, dict):
        raise ProviderError(ErrorCode.INVALID_RESULT)
    return pages.get("value")


def _published_at(value: object, *, bocha_crawled: bool = False) -> datetime | None:
    """仅采信带时区的发布时间。缺失或无法解析时保留未知，绝不用抓取时刻补齐。"""
    if not isinstance(value, str) or len(value) > 64:
        return None
    # 只有博查 dateLastCrawled 的 Z 是北京时间标记，其他发布时间的 Z 均表示 UTC。
    if bocha_crawled and value.endswith("Z"):
        value = value[:-1] + "+08:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _search_hit(
    title: object,
    url: object,
    snippets: tuple[object, ...],
    fetched_at: datetime,
    published_at: datetime | None,
) -> SearchHit | None:
    """仅清洗协议明确选取的字段，按优先级采用首个有效摘要，不主动访问命中地址。"""
    if not isinstance(title, str) or not isinstance(url, str):
        return None
    try:
        # 保留查询参数用于准确选择阅读目标（例如按文章 ID 查询）；片段不发往服务器。
        url = url.partition("#")[0]
        _public_parts(url)
        title = _bounded_text(title, 512, html=True)
        for value in snippets:
            if isinstance(value, str):
                snippet = _bounded_text(value, _SNIPPET_BYTES, html=True)
                if title and snippet:
                    return SearchHit(title, url, snippet, fetched_at, published_at)
    except ProviderError:
        # 上游可混入坏链接或无效文本，只舍弃该条；不把供应商数据放入错误。
        return None
    return None


class _Search(ABC):
    """共用受限搜索传输与结果复核。组合根按发布版成对提供主机和密钥，适配器不做供应商回退。"""

    _path: str

    def __init__(
        self,
        api_key: str,
        *,
        api_host: str,
        http: EvidenceHttp | None = None,
        timeout_limit: int = 8,
    ) -> None:
        # 主机只能是单个 ASCII 域名。注入测试传输也必须先校验，协议、端口、路径均不可配置。
        if not isinstance(api_host, str) or not api_host.isascii() or not _is_public_host(api_host.lower()):
            raise ProviderError(ErrorCode.NOT_CONFIGURED)
        host = api_host.lower()
        self._url = f"https://{host}{self._path}"
        self._api_key = api_key
        self._http = http if http is not None else EvidenceHttp((host,), timeout_limit=timeout_limit)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        """仅向本实例的固定地址提交一次，响应须为有界 UTF-8 JSON 对象，不传播上游错误正文。"""
        _, _, source = _request_text(
            self._http,
            "POST",
            self._url,
            max_bytes=_SEARCH_BYTES,
            media_types=_SEARCH_MEDIA,
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            json_body=body,
        )
        try:
            envelope = json.loads(source)
        except (ValueError, RecursionError):
            raise ProviderError(ErrorCode.INVALID_RESULT) from None
        if not isinstance(envelope, dict):
            raise ProviderError(ErrorCode.INVALID_RESULT)
        return envelope

    @abstractmethod
    def _pages(self, request: SearchRequest) -> object:
        """按各自协议构造请求，提取尚未验证的结果数组。"""

    @abstractmethod
    def _hit(self, item: dict[str, Any], fetched_at: datetime) -> SearchHit | None:
        """只映射当前协议声明的字段，避免混用不同供应商的摘要及时间语义。"""

    def search(self, request: SearchRequest) -> SearchResult:
        check(isinstance(request, SearchRequest))
        # 仅使用组合根提供的凭据，不从环境读取，也不允许输入控制请求头边界。
        if not isinstance(self._api_key, str) or re.fullmatch(r"[!-~]{1,4096}", self._api_key) is None:
            raise ProviderError(ErrorCode.NOT_CONFIGURED)
        try:
            request.query.encode("utf-8")
        except UnicodeError:
            raise ProviderError(ErrorCode.INVALID_REQUEST) from None

        items = self._pages(request)
        if not isinstance(items, list) or len(items) > 50:
            raise ProviderError(ErrorCode.INVALID_RESULT)
        hits: list[SearchHit] = []
        fetched_at = datetime.now(timezone.utc)
        for item in items:
            if not isinstance(item, dict):
                continue
            hit = self._hit(item, fetched_at)
            # 两种协议都在本地按精确闭区间复核。任一边界存在时排除未知时间，
            # 先过滤再计入请求上限，避免无效记录挤占自动情报的候选名额。
            if hit is None:
                continue
            published = hit.published_at
            if (request.since is not None and (published is None or published < request.since)) or (
                request.until is not None and (published is None or published > request.until)
            ):
                continue
            hits.append(hit)
            if len(hits) == request.limit:
                break
        result = SearchResult(tuple(hits))
        result.validate_for(request)
        return result


class BochaSearch(_Search):
    """博查兼容协议。默认使用原内置域名，自定义主机沿用相同路径与日期语义。"""

    _path = "/v1/web-search"

    def __init__(
        self,
        api_key: str,
        *,
        api_host: str = _BOCHA_HOST,
        http: EvidenceHttp | None = None,
        timeout_limit: int = 8,
    ) -> None:
        super().__init__(api_key, api_host=api_host, http=http, timeout_limit=timeout_limit)

    def _pages(self, request: SearchRequest) -> object:
        freshness = "noLimit"
        # 博查只接受日期或闭区间，且无 language 参数。不发送未声明字段；
        # 精确时间及单端时间边界按供应商发布时间在本地校验，未知时间不视为命中。
        if request.since is not None and request.until is not None:
            try:
                since = request.since.astimezone(_BOCHA_ZONE).date().isoformat()
                until = request.until.astimezone(_BOCHA_ZONE).date().isoformat()
            except (ValueError, OverflowError):
                raise ProviderError(ErrorCode.INVALID_REQUEST) from None
            freshness = since if since == until else f"{since}..{until}"

        envelope = self._post(
            {"query": request.query, "count": request.limit, "summary": True, "freshness": freshness}
        )
        return _bocha_pages(envelope)

    def _hit(self, item: dict[str, Any], fetched_at: datetime) -> SearchHit | None:
        published = _published_at(item.get("datePublished")) or _published_at(
            item.get("dateLastCrawled"), bocha_crawled=True
        )
        return _search_hit(
            item.get("name"),
            item.get("url"),
            (item.get("summary"), item.get("snippet")),
            fetched_at,
            published,
        )


class JsonSearch(_Search):
    """通用 JSON 搜索协议。必须显式提供 api_host，避免缺少配置时将凭据发给内置服务。"""

    _path = "/v1/search"

    def _pages(self, request: SearchRequest) -> object:
        # 协议只接收公开查询和条数，时间窗口及语言不透传。
        return self._post({"query": request.query, "limit": request.limit}).get("results")

    def _hit(self, item: dict[str, Any], fetched_at: datetime) -> SearchHit | None:
        return _search_hit(
            item.get("title"),
            item.get("url"),
            (item.get("snippet"),),
            fetched_at,
            _published_at(item.get("published_at")),
        )


class PublicWebFetch:
    """读取单个白名单页面，不继承搜索凭据或隐式读取搜索命中。"""

    def __init__(
        self, allowed_hosts: tuple[str, ...], *, http: EvidenceHttp | None = None, timeout_limit: int = 8
    ) -> None:
        check(isinstance(allowed_hosts, tuple))
        check(all(isinstance(host, str) and _is_public_host(host.lower()) for host in allowed_hosts))
        self._hosts = tuple(dict.fromkeys(host.lower() for host in allowed_hosts))
        self._http = http if http is not None else EvidenceHttp(self._hosts, timeout_limit=timeout_limit)

    def fetch(self, request: WebFetchRequest) -> WebFetchResult:
        check(isinstance(request, WebFetchRequest))
        parts = _public_parts(request.url)
        if not self._hosts:
            raise ProviderError(ErrorCode.NOT_CONFIGURED)
        check(parts.hostname in self._hosts)

        # 输入决定更小的预算。发送查询参数以读取准确资源，但展示地址不保留它们。
        # 传输负责 DNS/实际 IP、HTTPS、禁止跨跳、响应流上限和连接关闭；解析只在内存中工作。
        budget = min(request.max_bytes, _PAGE_BYTES)
        body, media, source = _request_text(
            self._http,
            "GET",
            request.url,
            max_bytes=budget,
            media_types=_PAGE_MEDIA,
            headers={"Accept": "text/plain, text/html"},
        )
        display_url = urlunsplit(("https", parts.netloc.lower(), parts.path, "", ""))
        result = WebFetchResult(
            display_url,
            _bounded_text(source, budget, html=media == "text/html"),
            datetime.now(timezone.utc),
            sha256(body).hexdigest(),
        )
        result.validate_for(request)
        return result
