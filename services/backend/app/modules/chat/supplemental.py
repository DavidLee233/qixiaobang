"""在 worker 短事务之间编排外部资料。各端口只能获得该能力所需的最少输入。

不允许模型发起工具调用。公开网页仅由搜索结果触发；解析文本不写文件、知识库
或任务快照。引用与摘录成对生成，保留页、段落、表格及来源类型。
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from app.modules.evidence_admin.public import CallDenied, Kind, partner_search
from app.providers.chat import ChatMessage, ChatRequest
from app.providers.common import ErrorCode, ObjectRef, ProviderError
from app.providers.media import ParseRequest, ParseResult, ProviderJob, UploadDocumentParser
from app.providers.retrieval import SearchProvider, SearchRequest, WebFetchProvider, WebFetchRequest
from .source_config import SourceConfig, read_key


# 预算覆盖 JSON 转义产生的额外字节，而不只统计原始字符。
SUPPLEMENT_BYTES = 6000
POLL_LIMIT = 12
POLL_SECONDS = 10
WEB_LIMIT = 256 * 1024


def initial_status(sources: dict[str, Any]) -> dict[str, str]:
    return {
        "search": "pending" if sources.get("public_query") else "not_requested",
        "web": "pending" if sources.get("read_web") else "not_requested",
        "document": "pending" if sources.get("document_id") else "not_requested",
    }


class SourceFailure(Exception):
    """仅携带应用自定义原因和状态；供应商载荷、文件字节不进入异常。"""

    def __init__(self, code: str, status: dict[str, str]):
        super().__init__(code)
        self.code, self.status = code, dict(status)


@dataclass(frozen=True)
class Providers:
    search: SearchProvider | None = None
    web: WebFetchProvider | None = None
    document: UploadDocumentParser | None = None


def providers(config: SourceConfig, intent: dict[str, Any], preflight: Callable[[], None]) -> Providers:
    from app.providers.adapters.mineru import MinerU
    from app.providers.adapters.web_evidence import BochaSearch, PublicWebFetch

    search: SearchProvider | None = None
    if intent.get("public_query"):
        route = config.search
        if route.target:
            search = partner_search(route.target, route.credential(), route.timeout)
        else:
            key = route.credential() if route.encrypted else read_key(config.bocha_path)
            search = BochaSearch(key, timeout_limit=route.timeout)
    return Providers(
        search,
        PublicWebFetch(config.web_hosts, timeout_limit=config.web.timeout)
        if intent.get("read_web")
        else None,
        MinerU(
            config.document.credential() if config.document.encrypted else read_key(config.mineru_path),
            config.upload_hosts,
            config.result_hosts,
            preflight=preflight,
            timeout_limit=config.document.timeout,
            api_host=config.document.target.host if config.document.target else "mineru.net",
        )
        if intent.get("document_id")
        else None,
    )


@dataclass(frozen=True)
class Prepared:
    request: ChatRequest = field(repr=False)
    refs: list[dict[str, Any]] = field(repr=False)
    status: dict[str, str]


def _url(value: str) -> str:
    # URL 查询、片段及凭据有机会包含追踪值或签名，既不持久化也不发给决策模型。
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.netloc.lower() not in {url.hostname, f"{url.hostname}:443"}
    ):
        return ""
    return url._replace(query="", fragment="").geturl()


def _short(value: str, maximum: int) -> str:
    # 忽略控制字符；UTF-8 截断不产生乱码。摘要/正文始终以不可信正文传入。
    clean = "".join(c for c in value if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127))
    return clean.encode("utf-8")[:maximum].decode("utf-8", errors="ignore").strip()


def gather(
    *,
    request: ChatRequest,
    run_id: str,
    snapshot: dict[str, Any],
    ref: ObjectRef | None,
    data: bytes | None,
    clients: Providers,
    permit: Callable[[Kind, int], AbstractContextManager[None]],
    web_hosts: tuple[str, ...],
) -> Prepared | ProviderJob:
    """PDF 先完成，之后仅搜索一次。待解析时只返回待续查的批次句柄。"""
    intent = snapshot["sources"]
    state = dict(snapshot["source_status"])
    local_refs = snapshot["evidence"]
    refs: list[dict[str, Any]] = []
    excerpts: list[dict[str, Any]] = []

    def add(
        kind: str,
        text: str,
        *,
        title: str,
        locator: str,
        source_id: str,
        url: str | None = None,
        fetched_at: str | None = None,
    ) -> bool:
        label = f"E{len(local_refs) + len(refs) + 1}"
        title, text = _short(title, 240), _short(text, 950)
        if not text:
            return False
        candidate = {"label": label, "kind": kind, "title": title, "locator": locator, "text": text}
        if len(json.dumps([*excerpts, candidate], ensure_ascii=False).encode()) > SUPPLEMENT_BYTES - 1000:
            return False
        excerpts.append(candidate)
        refs.append(
            {
                "label": label,
                "kind": kind,
                "title": title,
                "locator": locator,
                "source_id": source_id,
                "version": 1,
                "url": url,
                "fetched_at": fetched_at,
            }
        )
        return True

    if ref:
        job_id = snapshot.get("document_job")
        try:
            if clients.document is None:
                raise ProviderError(ErrorCode.NOT_CONFIGURED)
            parse = ParseRequest(ref, UUID(run_id))
            result: ProviderJob | ParseResult
            if not job_id:
                if data is None:
                    raise ProviderError(ErrorCode.INVALID_REQUEST)
                # 同一提交内的申请与上传合用一个许可；中间仍由适配器复验授权。
                with permit("document", 0):
                    result = clients.document.submit(parse, data)
            else:
                # 只按持久化轮询进度分配步骤号。进程重入不能再次消费同一步骤。
                with permit("document", int(snapshot.get("poll_count", 0)) + 1):
                    result = clients.document.poll(parse, job_id)
            if isinstance(result, ProviderJob) and result.state in {"queued", "running"}:
                if job_id and job_id != result.job_id:
                    raise ProviderError(ErrorCode.INVALID_RESULT)
                return result
            if not isinstance(result, ParseResult) or not job_id:
                raise ProviderError(ErrorCode.INVALID_RESULT)
            result.validate_for(parse)
            for block in result.blocks[:40]:
                location = f"第 {block.page} 页"
                if block.paragraph:
                    location += f" · 第 {block.paragraph} 段"
                if block.table:
                    location += f" · 第 {block.table} 表"
                add(
                    "document",
                    block.content,
                    title="所选 PDF",
                    locator=location,
                    source_id=str(ref.object_id),
                )
                if len(refs) >= 3:
                    break
            if not refs:
                raise ProviderError(ErrorCode.INVALID_RESULT)
            state["document"] = "parsed"
        except CallDenied as exc:
            state["document"] = "stopped"
            raise SourceFailure(exc.code, state) from None
        except ProviderError as exc:
            state["document"] = "failed"
            unknown = not job_id and exc.code not in {ErrorCode.INVALID_REQUEST, ErrorCode.NOT_CONFIGURED}
            raise SourceFailure(
                "document_submission_unknown" if unknown else "external_sources_failed",
                state,
            ) from None

    if query := intent.get("public_query"):
        web_read = False
        attempted_read = False
        try:
            if clients.search is None:
                raise ProviderError(ErrorCode.NOT_CONFIGURED)
            command = SearchRequest(query, limit=3)
            with permit("search", 0):
                found = clients.search.search(command)
                found.validate_for(command)
            state["search"] = "completed" if found.hits else "no_results"
            hits = 0
            for hit in found.hits:
                url = _url(hit.url)
                if not url:
                    continue
                source_id = hashlib.sha256(url.encode()).hexdigest()
                if clients.web and not attempted_read and urlsplit(url).hostname in web_hosts:
                    attempted_read = True
                    try:
                        # 读取原命中，查询参数可能决定所指文章；仅展示地址脱敏。
                        web_request = WebFetchRequest(hit.url.partition("#")[0], WEB_LIMIT)
                        with permit("web", 0):
                            read = clients.web.fetch(web_request)
                            read.validate_for(web_request)
                        if _url(read.final_url) == url and add(
                            "web",
                            read.content,
                            title=hit.title,
                            locator="网页正文摘录",
                            source_id=source_id,
                            url=url,
                            fetched_at=read.fetched_at.isoformat(),
                        ):
                            web_read = True
                            hits += 1
                            continue
                    except ProviderError:
                        # 仅本命中降级为摘要；不改写已经读取或验证的事实。
                        pass
                if add(
                    "search",
                    hit.snippet,
                    title=hit.title,
                    locator="公开搜索摘要",
                    source_id=source_id,
                    url=url,
                    fetched_at=hit.fetched_at.isoformat(),
                ):
                    hits += 1
            state["search"] = "completed" if hits else "no_results"
            if intent.get("read_web"):
                state["web"] = "read" if web_read else "summary_only"
        except CallDenied as exc:
            # 运营限制不能走网页传输失败的摘要降级路径，更不能继续发送模型。
            if not attempted_read:
                state["search"] = "stopped"
            if intent.get("read_web"):
                state["web"] = "stopped"
            raise SourceFailure(exc.code, state) from None
        except ProviderError:
            state["search"] = "failed"
            if intent.get("read_web"):
                state["web"] = "summary_only"
            raise SourceFailure("external_sources_failed", state) from None

    # 本地知识另有独立字节预算；外部摘录只能附加为用户资料。明确记录空结果。
    last = request.messages[-1].content
    payload: dict[str, Any] = json.loads(last) if local_refs else {"question": last, "evidence": []}
    payload["evidence"].extend(excerpts)
    payload["external_source_status"] = state
    if (
        len(json.dumps({"evidence": excerpts, "external_source_status": state}, ensure_ascii=False).encode())
        > SUPPLEMENT_BYTES
    ):
        raise SourceFailure("external_sources_failed", state)
    message = ChatMessage("user", json.dumps(payload, ensure_ascii=False))
    return Prepared(
        ChatRequest((*request.messages[:-1], message), request.max_output_tokens), [*local_refs, *refs], state
    )
