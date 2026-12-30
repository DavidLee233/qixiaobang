"""独立 OCR 网关协议 v1。一次只识别已授权的单张 PNG，不接收 URL 或文件引用。

传输复用固定 DNS、HTTPS、禁重定向和限流式读取的证据端口。计量与授权
由应用层先提交，适配器不排队、不重试、不保留密钥或厂商错误正文。
"""

import base64
import json
from typing import Any

from app.providers.common import ErrorCode, ProviderError
from .evidence_http import EvidenceHttp, safe_host
from .local_document import LocalBlock
from .local_ocr import OcrParseError, MAX_LONG_OCR_PAGES
from .local_pdf import MAX_BLOCKS, MAX_TEXT_BYTES

EXTERNAL_OCR_VERSION = "external-pdf-ocr-async-v1"
ENDPOINT = "https://{host}/v1/ocr"
MAX_RESPONSE = 1024 * 1024


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """拒绝歧义响应，避免重复键覆盖页号或更早的低置信度。"""
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError
    return row


def _parse(data: bytes, page: int) -> tuple[LocalBlock, ...]:
    """只接受原页码与完整有序的文字行；不接受回调、下载地址或上游自定义定位。"""
    try:
        payload = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        if (
            not isinstance(payload, dict)
            or set(payload) != {"page", "lines"}
            or type(payload["page"]) is not int
            or payload["page"] != page
            or not isinstance(payload["lines"], list)
        ):
            raise ValueError
        if not payload["lines"]:
            raise OcrParseError("ocr_no_text")
        if len(payload["lines"]) > MAX_BLOCKS:
            raise OcrParseError("ocr_limit_exceeded")
        blocks = []
        size = 0
        for number, row in enumerate(payload["lines"], 1):
            if not isinstance(row, dict) or set(row) != {"text", "confidence"}:
                raise ValueError
            value, score = row["text"], row["confidence"]
            if (
                not isinstance(value, str)
                or not value.strip()
                or "\ufffd" in value
                or any(ord(c) < 32 or ord(c) == 127 for c in value)
                or type(score) not in (int, float)
                or not 0 <= score <= 1
            ):
                raise ValueError
            if score < 0.8:
                raise OcrParseError("ocr_low_confidence")
            size += len(value.encode("utf-8")) + int(number > 1)
            if size > MAX_TEXT_BYTES:
                raise OcrParseError("ocr_limit_exceeded")
            blocks.append(LocalBlock(f"page:{page};paragraph:{number}", value.strip()))
        return tuple(blocks)
    except (ValueError, RecursionError):
        raise OcrParseError("ocr_invalid") from None


def recognize_page(
    host: str, key: str, timeout: int, page: int, png: bytes, *, http: EvidenceHttp | None = None
) -> tuple[LocalBlock, ...]:
    """仅发送页码、像素和该能力的 Bearer 凭据，不带租户、原件名称或任务号。"""
    if (
        not safe_host(host)
        or not key
        or len(key) > 4096
        or any(not 33 <= ord(c) <= 126 for c in key)
        or type(timeout) is not int
        or not 1 <= timeout <= 8
        or type(page) is not int
        or not 1 <= page <= MAX_LONG_OCR_PAGES
        or not png.startswith(b"\x89PNG\r\n\x1a\n")
        or len(png) > 8 * 1024 * 1024
    ):
        raise ProviderError(ErrorCode.INVALID_REQUEST)
    client = http or EvidenceHttp((host,), timeout_limit=timeout)
    result = client.request(
        "POST",
        ENDPOINT.format(host=host),
        headers={"Authorization": "Bearer " + key},
        json_body={"page": page, "png_base64": base64.b64encode(png).decode("ascii")},
        timeout=timeout,
        max_bytes=MAX_RESPONSE,
        media_types=("application/json",),
    )
    if result.media_type != "application/json" or len(result.body) > MAX_RESPONSE:
        raise OcrParseError("ocr_invalid")
    return _parse(result.body, page)
