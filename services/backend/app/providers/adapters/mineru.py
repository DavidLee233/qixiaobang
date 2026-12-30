"""MinerU Cloud v4 的单文件 PDF 适配器；只处理调用方已授权读取的文件字节。

调用方负责租户授权、源版本、预算和任务持久化，并在数据库事务之外调用本适配器。
适配器不读取磁盘、不记录签名链接、不自动重试，也不把本地取消当作远程删除。
"""

from collections.abc import Callable
from html.parser import HTMLParser
from io import BytesIO
import json
import re
import stat
from struct import error as StructError
from typing import Any
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from app.providers.common import ErrorCode, ProviderError, check, public_url
from app.providers.media import ParsedBlock, ParseRequest, ParseResult, ProviderJob

from .evidence_http import EvidenceHttp, safe_host


_API_HOST = "mineru.net"
_PDF = "application/pdf"
_FILE_NAME = "decision.pdf"
_BATCH_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_PDF_HEADER = re.compile(rb"%PDF-(?:1\.[0-7]|2\.0)(?:\r|\n)")
_JSON_TYPES = ("application/json",)
_ZIP_TYPES = ("application/zip", "application/x-zip-compressed", "application/octet-stream")
_JOB_STATES = {
    "waiting-file": "queued",
    "pending": "queued",
    "running": "running",
    "converting": "running",
    "failed": "failed",
}

# 传输上限与解压上限分开。未采用的资源也计入目录检查，但从不打开解压。
_MAX_API_BYTES = 256 * 1024
_MAX_ZIP_BYTES = 16 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 2048
_MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
_MAX_CONTENT_BYTES = 8 * 1024 * 1024
_MAX_COMPRESSION_RATIO = 200
_MAX_BLOCKS = 10000
_MAX_PAGE = 600
_MAX_BLOCK_CHARS = 65536
_MAX_TEXT_CHARS = 1048576


class MinerU:
    """分离 API、签名上传、结果下载；后两者不接收 API 凭据。"""

    def __init__(
        self,
        api_key: str,
        upload_hosts: tuple[str, ...],
        result_hosts: tuple[str, ...],
        *,
        api_host: str = _API_HOST,
        api_http: EvidenceHttp | None = None,
        upload_http: EvidenceHttp | None = None,
        result_http: EvidenceHttp | None = None,
        preflight: Callable[[], None] | None = None,
        timeout_limit: int = 8,
    ) -> None:
        if not isinstance(api_key, str) or re.fullmatch(r"[!-~]{1,4096}", api_key) is None:
            raise ProviderError(ErrorCode.NOT_CONFIGURED)
        # 组合根只传已选供应商的域名和对应凭据。即便注入传输，也先拒绝 URL、
        # 端口和保留域；API 主机不会自动取得上传或下载权限，反向亦然。
        api_hosts = _hostnames((api_host,))
        self._api = f"https://{api_hosts[0]}/api/v4"
        self._api_key = api_key
        self._upload_hosts = _hostnames(upload_hosts)
        self._result_hosts = _hostnames(result_hosts)
        self._preflight = preflight
        # EvidenceHttp 负责每次连接的公网地址、关闭重定向及流式读取限额。
        # 注入的传输也要通过本模块的精确域名和响应结构检查。
        self._api_http = (
            api_http if api_http is not None else EvidenceHttp(api_hosts, timeout_limit=timeout_limit)
        )
        self._upload_http = (
            upload_http
            if upload_http is not None
            else EvidenceHttp(self._upload_hosts, timeout_limit=timeout_limit)
        )
        self._result_http = (
            result_http
            if result_http is not None
            else EvidenceHttp(self._result_hosts, timeout_limit=timeout_limit)
        )

    def submit(self, request: ParseRequest, data: bytes) -> ProviderJob:
        """核对已读字节并申请、消费一个上传链接；上传成功后由 MinerU 自动排队。

        data_id 复用调用方持久化的 UUID，用于结果关联；它不保证 MinerU 去重。
        调用方应串行领取提交权，遇到不确定结果时不要盲目重投。
        """
        _validate_pdf(request, data)
        envelope = self._api_data(
            "POST",
            "/file-urls/batch",
            json_body={
                "files": [{"name": _FILE_NAME, "data_id": str(request.idempotency_key)}],
                "model_version": "vlm",
            },
        )
        batch_id = _batch_id(envelope.get("batch_id"), result=True)
        urls = envelope.get("file_urls")
        if not isinstance(urls, list) or len(urls) != 1:
            raise ProviderError(ErrorCode.INVALID_RESULT)
        url = _signed_url(urls[0], self._upload_hosts)
        # 签名覆盖原始路径和查询串；不重建 URL，也不设置 Content-Type。
        # 批次已创建；若调用方复核授权失败，立即停止，不上传字节也不尝试远程撤销。
        if self._preflight is not None:
            self._preflight()
        _request(self._upload_http, "PUT", url, max_bytes=1024, media_types=(), body=data)
        return ProviderJob(batch_id, "queued")

    def poll(self, request: ParseRequest, job_id: str) -> ProviderJob | ParseResult:
        """查询一次；只有匹配该单文件任务且状态为 done 时才读取一次 ZIP。"""
        check(isinstance(request, ParseRequest) and request.source.media_type == _PDF)
        batch_id = _batch_id(job_id, result=False)
        data = self._api_data("GET", f"/extract-results/batch/{batch_id}")
        results = data.get("extract_result")
        if data.get("batch_id") != batch_id or not isinstance(results, list) or len(results) != 1:
            raise ProviderError(ErrorCode.INVALID_RESULT)
        row = results[0]
        if (
            not isinstance(row, dict)
            or row.get("data_id") != str(request.idempotency_key)
            or row.get("file_name") != _FILE_NAME
            or not isinstance(row.get("state"), str)
        ):
            raise ProviderError(ErrorCode.INVALID_RESULT)
        state = row["state"]
        if state in _JOB_STATES:
            # err_msg、full_zip_url 和 trace_id 都不是任务元数据。
            return ProviderJob(batch_id, _JOB_STATES[state])
        if state != "done":
            raise ProviderError(ErrorCode.INVALID_RESULT)
        url = _signed_url(row.get("full_zip_url"), self._result_hosts)
        # 在状态查询与下载之间再次复核权限；回调的安全错误直接交还调用方。
        if self._preflight is not None:
            self._preflight()
        archive = _request(self._result_http, "GET", url, max_bytes=_MAX_ZIP_BYTES, media_types=_ZIP_TYPES)
        # 块位置来自内容列表；不能从最大出现页推断页数或实际计费用量。
        return ParseResult(request.source, _content_blocks(_read_content_list(archive)))

    def _api_data(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        """仅向本实例的 API 发送凭据。路径由固定操作和已校验的批次号组成，签名地址另走独立传输。"""
        body = _request(
            self._api_http,
            method,
            self._api + path,
            max_bytes=_MAX_API_BYTES,
            media_types=_JSON_TYPES,
            headers={"Authorization": f"Bearer {self._api_key}"},
            json_body=json_body,
        )
        payload = _decode_json(body)
        if not isinstance(payload, dict) or type(payload.get("code")) is not int:
            raise ProviderError(ErrorCode.INVALID_RESULT)
        if payload["code"] != 0:
            raise ProviderError(ErrorCode.UPSTREAM)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ProviderError(ErrorCode.INVALID_RESULT)
        return data


def _validate_pdf(request: ParseRequest, data: bytes) -> None:
    check(isinstance(request, ParseRequest))
    if request.source.media_type != _PDF:
        raise ProviderError(ErrorCode.UNSUPPORTED)
    # ObjectRef 记录媒体和字节数，不含持久摘要。有无权限及是否读到正确版本由调用方核对。
    check(isinstance(data, bytes) and len(data) == request.source.size_bytes)
    check(_PDF_HEADER.match(data) is not None)


def _batch_id(value: object, *, result: bool) -> str:
    if not isinstance(value, str) or _BATCH_ID.fullmatch(value) is None:
        raise ProviderError(ErrorCode.INVALID_RESULT if result else ErrorCode.INVALID_REQUEST)
    return value


def _hostnames(values: tuple[str, ...]) -> tuple[str, ...]:
    """按用途分别校验整组主机。家庭网络保留域及其子域即使符合域名语法也不得出站。"""
    if not isinstance(values, tuple) or not values:
        raise ProviderError(ErrorCode.NOT_CONFIGURED)
    hosts = []
    for host in values:
        if not isinstance(host, str) or not host.isascii():
            raise ProviderError(ErrorCode.NOT_CONFIGURED)
        host = host.lower()
        if not safe_host(host) or host == "home.arpa" or host.endswith(".home.arpa"):
            raise ProviderError(ErrorCode.NOT_CONFIGURED)
        hosts.append(host)
    return tuple(hosts)


def _signed_url(value: object, hosts: tuple[str, ...]) -> str:
    if not isinstance(value, str) or not value.isascii() or "#" in value:
        raise ProviderError(ErrorCode.INVALID_RESULT)
    try:
        public_url(value)
        parts = urlsplit(value)
        host = parts.hostname
        if host not in hosts or parts.netloc.lower() not in (host, f"{host}:443") or not parts.path:
            raise ProviderError(ErrorCode.INVALID_RESULT)
    except (ValueError, ProviderError):
        raise ProviderError(ErrorCode.INVALID_RESULT) from None
    return value


def _request(
    http: EvidenceHttp,
    method: str,
    url: str,
    *,
    max_bytes: int,
    media_types: tuple[str, ...],
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    body: bytes | None = None,
) -> bytes:
    # 传输异常可能带完整签名 URL。只传稳定错误码，隐藏上游响应及异常链。
    try:
        response = http.request(
            method,
            url,
            max_bytes=max_bytes,
            media_types=media_types,
            timeout=8,
            headers=headers,
            json_body=json_body,
            body=body,
        )
    except ProviderError as exc:
        raise ProviderError(exc.code, retryable=exc.retryable) from None
    except TimeoutError:
        raise ProviderError(ErrorCode.TIMEOUT) from None
    except Exception:
        raise ProviderError(ErrorCode.UPSTREAM) from None
    if not isinstance(response.body, bytes) or len(response.body) > max_bytes:
        raise ProviderError(ErrorCode.INVALID_RESULT)
    if (media_types and response.media_type not in media_types) or (not media_types and response.body):
        raise ProviderError(ErrorCode.INVALID_RESULT)
    return response.body


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError
        obj[key] = value
    return obj


def _invalid_constant(_: str) -> None:
    raise ValueError


def _decode_json(body: bytes) -> Any:
    try:
        return json.loads(
            body.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
    except (ValueError, RecursionError):
        raise ProviderError(ErrorCode.INVALID_RESULT) from None


def _read_content_list(body: bytes) -> Any:
    """检查整份 ZIP 的目录，再读取唯一的内容列表；不调用 extract 或创建临时文件。"""
    if not body.startswith(b"PK\x03\x04"):
        raise ProviderError(ErrorCode.INVALID_RESULT)
    try:
        with ZipFile(BytesIO(body)) as archive:
            members = archive.infolist()
            check(1 <= len(members) <= _MAX_ARCHIVE_ENTRIES, result=True)
            seen: set[str] = set()
            total = 0
            candidates = []
            for member in members:
                name = member.orig_filename
                path = name.removesuffix("/")
                check(
                    0 < len(name) <= 512
                    and not any(c in "\\:" or ord(c) < 32 or ord(c) == 127 for c in name)
                    and not any(part in ("", ".", "..") for part in path.split("/"))
                    and path.casefold() not in seen,
                    result=True,
                )
                seen.add(path.casefold())
                file_type = stat.S_IFMT(member.external_attr >> 16)
                check(file_type in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG), result=True)
                total += member.file_size
                check(
                    not member.flag_bits & 1
                    and member.compress_type in (ZIP_STORED, ZIP_DEFLATED)
                    and total <= _MAX_UNCOMPRESSED_BYTES
                    and member.file_size <= _MAX_COMPRESSION_RATIO * member.compress_size,
                    result=True,
                )
                if not member.is_dir() and path.endswith("_content_list.json"):
                    candidates.append(member)
            check(len(candidates) == 1 and 0 < candidates[0].file_size <= _MAX_CONTENT_BYTES, result=True)
            member = candidates[0]
            with archive.open(member) as stream:
                raw = stream.read(_MAX_CONTENT_BYTES + 1)
                check(len(raw) == member.file_size, result=True)
    except (
        BadZipFile,
        EOFError,
        NotImplementedError,
        RuntimeError,
        ValueError,
        OSError,
        StructError,
        zlib.error,
    ):
        raise ProviderError(ErrorCode.INVALID_RESULT) from None
    return _decode_json(raw)


class _TableText(HTMLParser):
    """只保留表格可读文本及行列分隔；不渲染 HTML、不读取属性或图像。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._cells = 0
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "svg", "iframe", "object"):
            self._hidden += 1
        elif not self._hidden:
            if tag in ("td", "th"):
                if self._cells:
                    self.parts.append(" | ")
                self._cells += 1
            elif tag == "br":
                self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "svg", "iframe", "object") and self._hidden:
            self._hidden -= 1
        elif tag == "tr" and not self._hidden:
            self.parts.append("\n")
            self._cells = 0

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def _content_blocks(content: object) -> tuple[ParsedBlock, ...]:
    """只消费 v1 内容列表；页码取实际 page_idx，段和表各自在页内计序。"""
    if not isinstance(content, list) or len(content) > _MAX_BLOCKS:
        raise ProviderError(ErrorCode.INVALID_RESULT)
    blocks: list[ParsedBlock] = []
    ordinals: dict[tuple[int, str], int] = {}
    total = 0
    for entry in content:
        if not isinstance(entry, dict) or not isinstance(entry.get("type"), str):
            raise ProviderError(ErrorCode.INVALID_RESULT)
        kind = entry["type"]
        page_idx = entry.get("page_idx")
        if type(page_idx) is not int or not 0 <= page_idx < _MAX_PAGE:
            raise ProviderError(ErrorCode.INVALID_RESULT)
        if kind not in ("text", "table"):
            continue  # 图片、附录资源等不作可引用的段落或表格。
        page = page_idx + 1
        value = entry.get("text" if kind == "text" else "table_body")
        if not isinstance(value, str) or len(value) > _MAX_BLOCK_CHARS:
            raise ProviderError(ErrorCode.INVALID_RESULT)
        ordinal = ordinals.get((page, kind), 0) + 1
        ordinals[(page, kind)] = ordinal
        if kind == "table":
            # 若供应商合并跨页表格，位置仍是其报告的表格锚点；不推造单元格页码。
            parser = _TableText()
            try:
                parser.feed(value)
                parser.close()
            except (AssertionError, ValueError):
                raise ProviderError(ErrorCode.INVALID_RESULT) from None
            value = "".join(parser.parts)
        value = value.strip()
        if not value:
            continue
        try:
            value.encode("utf-8")  # JSON 转义可产生孤立代理项，后续写入 UTF-8 之前拒绝。
        except UnicodeError:
            raise ProviderError(ErrorCode.INVALID_RESULT) from None
        total += len(value)
        check(total <= _MAX_TEXT_CHARS, result=True)
        if kind == "text":
            blocks.append(ParsedBlock(value, page, paragraph=ordinal))
        else:
            blocks.append(ParsedBlock(value, page, table=ordinal))
    return tuple(blocks)
