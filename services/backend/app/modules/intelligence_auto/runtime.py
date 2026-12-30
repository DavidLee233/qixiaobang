"""自动情报的受控公开采集边界；不管理任务、Session、预算账本或持久化。

宿主先冻结租户配置、公开查询和时间窗口，再在事务外调用 collect。每次出站
前由 preflight 重验授权、取消状态及本次发送许可；回调异常立即中断，不重试，
不把已取得的部分结果当作成功交付。测试仅通过 Clients 注入合成提供方。
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from sqlalchemy.orm import Session

from app.modules.chat.source_config import read_key
from app.modules.evidence_admin.public import Kind, Route, published, partner_search
from app.modules.task_usage.policy import load_policy
from app.providers.adapters.evidence_http import safe_host
from app.providers.adapters.web_evidence import BochaSearch, PublicWebFetch
from app.providers.common import ErrorCode, ProviderError, check, public_url, timestamp
from app.providers.retrieval import (
    SearchProvider,
    SearchRequest,
    WebFetchProvider,
    WebFetchRequest,
)


_MAX_CALLS = 3
_PAGE_CONTENT_BYTES = 6000
_TOTAL_CONTENT_BYTES = 18000
_DOWNLOAD_BYTES = 1024 * 1024


def _valid_hosts(hosts: tuple[str, ...]) -> bool:
    """只授权规范的精确域名；公网解析及连接绑定仍由既有传输层负责。"""
    return (
        isinstance(hosts, tuple)
        and 1 <= len(hosts) <= 20
        and all(
            isinstance(host, str)
            and safe_host(host)
            and host != "home.arpa"
            and not host.endswith(".home.arpa")
            for host in hosts
        )
    )


def _key_stat(path: str) -> tuple[int, int, int, int] | None:
    """只检查文件存在及代次，不打开密钥；部署路径和 OS 错误均不外传。"""
    try:
        source = Path(path)
        if path and source.is_file():
            info = source.stat()
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    except (OSError, ValueError):
        pass
    return None


@dataclass(frozen=True)
class AutoConfig:
    """租户级部署快照；ready 只判断可装配性，不表示授权或每日预算已领取。"""

    enabled: bool
    web_hosts: tuple[str, ...]
    key_file: str = field(repr=False)
    daily_scans: int
    search: Route = Route()
    web: Route = Route()

    @property
    def ready(self) -> bool:
        # 关闭或非法配置短路，连文件元数据都不读取；真实 Key 只在许可后打开。
        return (
            self.enabled is True
            and type(self.daily_scans) is int
            and 1 <= self.daily_scans <= 24
            and _valid_hosts(self.web_hosts)
            and isinstance(self.key_file, str)
            and self.search.enabled
            and self.web.enabled
            and (
                bool(self.search.encrypted) or (bool(self.key_file) and _key_stat(self.key_file) is not None)
            )
        )

    def stamp(self) -> str:
        """返回内部快照摘要，供宿主重验配置；绝不读取或返回 Key/原路径。

        文件路径先摘要，再与 stat 代次、开关、限额及域名整体摘要。stat 是低成本
        变更探测，不保证发现保留全部元数据的内容替换；宿主不可把 stamp 当凭据。
        此值仅用于内部比较，不作为 HTTP 参数或请求头。
        """
        path_digest = sha256(self.key_file.encode("utf-8")).hexdigest()
        payload = (
            self.enabled,
            self.web_hosts,
            self.daily_scans,
            path_digest,
            _key_stat(self.key_file) if self.enabled else None,
        )
        # 原部署从未发布时维持既有印记，草稿改动不打断任务。发布或停用改变代次，
        # 必须由下一个周期重新取得许可，不能在同一任务中换凭据或读取目录。
        active = (self.search.version, self.web.version)
        value = (payload, active) if any(active) else payload
        if self.search.target:
            return sha256(json.dumps([value, self.search.target.provider.stamp]).encode()).hexdigest()
        return sha256(json.dumps(value, ensure_ascii=True).encode("ascii")).hexdigest()


def effective(session: Session, config: AutoConfig) -> AutoConfig:
    """自动采集同时要求搜索及网页均可用。运营名单、日上限只能收紧部署。

    在发放意图、领取、逐次许可及交接所在的短事务内读取发布版，数据库连接
    不跨公网请求。密文来源不依赖挂载文件代次，绝不回退到旧文件。
    """
    if not config.enabled:
        return config
    routes = published(session, ("search", "web"))
    search, web = routes["search"], routes["web"]
    hosts = web.hosts or config.web_hosts
    return replace(
        config,
        enabled=search.enabled and web.enabled and set(hosts) <= set(config.web_hosts),
        web_hosts=hosts,
        key_file="" if search.encrypted else config.key_file,
        daily_scans=min(config.daily_scans, search.scans, web.scans),
        search=search,
        web=web,
    )


def load_config(tenant_id: str) -> AutoConfig:
    """独立开关默认关闭，并且与任务策略及租户名单取交集，不借用问答开关。

    非法日次数、空/非法/过长主机名单均关闭能力，不采用宽松默认值。这里不
    读取 Key、不建联网客户端；daily_scans 的跨 worker 计数由宿主事务实现。
    """
    disabled = AutoConfig(False, (), "", 0)
    if os.getenv("QXB_INTELLIGENCE_AUTO_ENABLED", "0") != "1":
        return disabled
    policy = load_policy()
    if not policy.enabled or tenant_id not in policy.allowed_tenants:
        return disabled
    try:
        scans = int(os.getenv("QXB_INTELLIGENCE_AUTO_DAILY_SCANS", "0"))
    except ValueError:
        return disabled
    hosts = tuple(
        value.strip().lower() for value in os.getenv("QXB_EVIDENCE_WEB_HOSTS", "").split(",") if value.strip()
    )
    if not 1 <= scans <= 24 or not _valid_hosts(hosts):
        return disabled
    return AutoConfig(True, tuple(dict.fromkeys(hosts)), os.getenv("QXB_BOCHA_KEY_FILE", ""), scans)


@dataclass
class Clients:
    """仅进程内的两个独立端口；测试替身不改变生产配置的关闭语义。"""

    search: SearchProvider
    web: WebFetchProvider


@dataclass(frozen=True)
class Page:
    """只交付实际读取的正文及来源；指纹标识适配器原文版本而非裁剪后摘录。"""

    title: str = field(repr=False)
    content: str = field(repr=False)
    url: str
    fetched_at: datetime
    published_at: datetime
    fingerprint: str


def _canonical_url(url: str, hosts: tuple[str, ...]) -> str | None:
    """拒绝查询和片段（包括空分隔符），不剥掉危险部分后再访问另一个资源。

    只规范化主机大小写、默认 443 端口和根路径，以便跨查询去重；路径不解码、
    不扩展子域名、不做 DNS。仅此纯 URL 校验可把不合规命中视为不可读来源。
    """
    try:
        public_url(url)
        parts = urlsplit(url)
        host = parts.hostname or ""
        if "?" in url or "#" in url or host not in hosts or parts.netloc.lower() not in (host, f"{host}:443"):
            return None
        return urlunsplit(("https", host, parts.path or "/", "", ""))
    except (ProviderError, ValueError):
        return None


def _content_excerpt(content: str, budget: int) -> str:
    """按 UTF-8 字节裁剪实际正文，仅丢弃末尾不完整字符，不补摘要或伪造全文。

    原文有非法代理码位时拒绝结果；errors=ignore 只处理已严格编码后的字节边界。
    不附加超预算提示，调用方应把 Page.content 展示为最多 6000 字节的正文摘录。
    """
    try:
        encoded = content.strip().encode("utf-8")
    except UnicodeError:
        raise ProviderError(ErrorCode.INVALID_RESULT) from None
    return encoded[:budget].decode("utf-8", errors="ignore").rstrip()


def collect(
    *,
    queries: tuple[str, ...],
    since: datetime,
    until: datetime,
    config: AutoConfig,
    preflight: Callable[[Kind, int], AbstractContextManager[None]],
    clients: Clients | None = None,
) -> tuple[Page, ...]:
    """以闭区间发布时间采集至多三个页面，最多三次搜索和三次网页读取。

    输入查询由主层完成公开性审核，本层只防止调用次数/长度越界。未知发布时间
    永不当作最新；摘要仅用于搜索端口，不进入 Page。每次出站前重验许可，失败
    原样抛出 ProviderError 或未知异常；无重试、无备用域名、无部分成功落库。
    真实工厂只在 ready 且首次 preflight 成功后调用；调用方负责事务外执行和
    最终授权重验。三个本地计数仅约束一次 collect，不取代跨任务日配额。
    """
    if not config.ready:
        raise ProviderError(ErrorCode.NOT_CONFIGURED)
    check(isinstance(queries, tuple) and 1 <= len(queries) <= _MAX_CALLS)
    check(all(isinstance(query, str) and query.strip() and len(query) <= 160 for query in queries))
    timestamp(since)
    timestamp(until)
    check(since <= until)

    pages: list[Page] = []
    seen: set[str] = set()
    reads = 0
    content_bytes = 0
    for index, query in enumerate(queries):
        if reads >= _MAX_CALLS:
            break
        request = SearchRequest(query=query, limit=3, since=since, until=until)
        with preflight("search", index):
            if clients is None:
                # 禁止在配置探测/排队阶段装配；两个实例不共享搜索认证头、Cookie 或代理。
                key = config.search.credential() if config.search.encrypted else read_key(config.key_file)
                clients = Clients(
                    partner_search(config.search.target, key, config.search.timeout)
                    if config.search.target
                    else BochaSearch(key, timeout_limit=config.search.timeout),
                    PublicWebFetch(config.web_hosts, timeout_limit=config.web.timeout),
                )
            result = clients.search.search(request)
            result.validate_for(request)
        for hit in result.hits:
            if reads >= _MAX_CALLS:
                break
            published = hit.published_at
            if published is None:
                continue
            timestamp(published)
            if not since <= published <= until:
                continue
            url = _canonical_url(hit.url, config.web_hosts)
            if url is None or url in seen:
                continue
            # 空正文仍消耗已发生的读取次数；重复命中直接跳过，不补搜或再次读取。
            seen.add(url)
            web_request = WebFetchRequest(url, max_bytes=_DOWNLOAD_BYTES)
            with preflight("web", reads):
                reads += 1
                read = clients.web.fetch(web_request)
                try:
                    read.validate_for(web_request)
                except UnicodeError:
                    # 合成/第三方端口也可能交回孤立代理码位；这是明确的编码契约错误。
                    raise ProviderError(ErrorCode.INVALID_RESULT) from None
            final_url = _canonical_url(read.final_url, config.web_hosts)
            # 即使新地址仍在允许名单内，也不能以最终 URL 掩盖一次隐式跳转。
            check(final_url is not None and final_url == url, result=True)
            assert final_url is not None
            excerpt = _content_excerpt(
                read.content, min(_PAGE_CONTENT_BYTES, _TOTAL_CONTENT_BYTES - content_bytes)
            )
            if not excerpt:
                continue
            content_bytes += len(excerpt.encode("utf-8"))
            pages.append(Page(hit.title, excerpt, final_url, read.fetched_at, published, read.fingerprint))
    return tuple(pages)
