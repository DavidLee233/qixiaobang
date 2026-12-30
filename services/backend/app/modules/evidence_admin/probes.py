"""显式运行的协议自检。用固定内存响应驱动正式适配器，完全替代网络传输。

不接受任意查询、网址、文件或请求头。凭据只有固定合成标记，不加载主密钥。
样例证明请求构造与响应解析可用，无法证明 DNS、实际服务、计费或文档识别质量。
"""

from io import BytesIO
import base64
import json
from time import perf_counter_ns
from typing import Any
from uuid import UUID
from zipfile import ZipFile

from app.providers.adapters.evidence_http import EvidenceHttp, EvidenceResponse
from app.providers.adapters.external_ocr import recognize_page
from app.providers.adapters.mineru import MinerU
from app.providers.adapters.web_evidence import BochaSearch, PublicWebFetch
from app.providers.common import ObjectRef, check
from app.providers.media import ParsedBlock, ParseRequest, ParseResult
from app.providers.retrieval import SearchRequest, WebFetchRequest

from .catalog import Target, resolve
from .public import partner_search
from .schemas import Kind, Options, ProbeResult
from .policy import ENDPOINTS


class _Local(EvidenceHttp):
    """故意不初始化真实 sender。脚本消费完毕后再次请求只会失败。"""

    def __init__(self, *steps: tuple[str, str, EvidenceResponse]):
        self.steps = iter(steps)

    def request(self, method: str, url: str, **kwargs: Any) -> EvidenceResponse:
        verb, expected, response = next(self.steps)
        check(method == verb and url == expected and len(response.body) <= kwargs["max_bytes"])
        return response


def _json(data: dict[str, Any], code: int = 0) -> EvidenceResponse:
    return EvidenceResponse(json.dumps({"code": code, "data": data}).encode(), "application/json")


def _document(target: Target | None) -> None:
    """仅用合成文件头和内存 ZIP 走申请、上传、轮询、下载及页段表定位。"""
    data = b"%PDF-1.7\nsynthetic\n%%EOF"
    request = ParseRequest(ObjectRef(UUID(int=1), 1, "application/pdf", len(data)), UUID(int=2))
    batch = str(UUID(int=3))
    address = target.provider.endpoint if target else ENDPOINTS["document"]
    uploads = target.uploads if target else ("upload.example.com",)
    results = target.results if target else ("result.example.com",)
    upload, result = f"https://{uploads[0]}/sample", f"https://{results[0]}/sample.zip"
    row = {
        "state": "done",
        "data_id": str(request.idempotency_key),
        "file_name": "decision.pdf",
        "full_zip_url": result,
    }
    api = _Local(
        ("POST", address + "/file-urls/batch", _json({"batch_id": batch, "file_urls": [upload]})),
        (
            "GET",
            address + "/extract-results/batch/" + batch,
            _json({"batch_id": batch, "extract_result": [row]}),
        ),
    )
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(
            "decision_content_list.json",
            json.dumps(
                [
                    {"type": "text", "page_idx": 0, "text": "合成库存"},
                    {"type": "table", "page_idx": 0, "table_body": "<table><tr><td>件数</td></tr></table>"},
                ]
            ),
        )
    adapter = MinerU(
        "synthetic",
        uploads,
        results,
        api_host=target.host if target else "mineru.net",
        api_http=api,
        upload_http=_Local(("PUT", upload, EvidenceResponse(b"", ""))),
        result_http=_Local(("GET", result, EvidenceResponse(stream.getvalue(), "application/zip"))),
    )
    job = adapter.submit(request, data)
    parsed = adapter.poll(request, job.job_id)
    check(
        job.state == "queued"
        and isinstance(parsed, ParseResult)
        and parsed.blocks == (ParsedBlock("合成库存", 1, paragraph=1), ParsedBlock("件数", 1, table=1))
    )


def exercise(kind: Kind, version: int, options: Options) -> ProbeResult:
    """耗时只计算本地适配器操作，结果固定为安全文字，不回传上游字段。"""
    start = perf_counter_ns()
    target = resolve(kind, options.provider) if options.provider else None
    if kind == "search":
        hit = {"name": "合成公告", "url": "https://news.example.com/sample", "summary": "库存变动"}
        response = _json({"webPages": {"value": [hit]}}, 200)
        if target and target.provider.adapter == "search_json_v1":
            row = {"title": hit["name"], "url": hit["url"], "snippet": hit["summary"]}
            response = EvidenceResponse(json.dumps({"results": [row]}).encode(), "application/json")
        address = target.provider.endpoint if target else ENDPOINTS["search"]
        mock = _Local(("POST", address, response))
        client = (
            partner_search(target, "synthetic", options.timeout_seconds, http=mock)
            if target
            else BochaSearch("synthetic", http=mock)
        )
        found = client.search(SearchRequest("合成公告", limit=1))
        check(
            len(found.hits) == 1
            and found.hits[0].url == hit["url"]
            and found.hits[0].snippet == hit["summary"]
        )
        details = "合成搜索返回 1 条，已核对标题、链接和摘要。"
        check(found.hits[0].title == hit["name"])
    elif kind == "web":
        url = f"https://{options.hosts[0]}/sample"
        html = "<p>合成网页</p><script>不可见</script>".encode()
        mock = _Local(("GET", url, EvidenceResponse(html, "text/html")))
        page = PublicWebFetch(tuple(options.hosts), http=mock).fetch(WebFetchRequest(url, max_bytes=1024))
        check(page.final_url == url and page.content == "合成网页")
        details = "合成网页正文提取成功，已检查脚本过滤和来源。"
    elif kind == "ocr":
        # 固定一像素 PNG 和模拟行，只验证协议和页定位，不代表实际识别精度。
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        host = options.hosts[0]
        raw = json.dumps({"page": 2, "lines": [{"text": "合成库存", "confidence": 0.94}]}).encode()
        mock = _Local(("POST", ENDPOINTS[kind].format(host=host), EvidenceResponse(raw, "application/json")))
        rows = recognize_page(host, "synthetic", options.timeout_seconds, 2, png, http=mock)
        check(len(rows) == 1 and rows[0].locator == "page:2;paragraph:1" and rows[0].content == "合成库存")
        details = "合成单页协议检查通过，已核对页码、置信度和段落。未连接外部服务。"
    else:
        _document(target)
        details = "模拟解析任务已完成，已核对第 1 页的段落和表格位置。"
    return ProbeResult(
        kind=kind,
        version=version,
        synthetic=True,
        passed=True,
        sample_count=1,
        elapsed_ms=(perf_counter_ns() - start) // 1_000_000,
        details=details,
    )
