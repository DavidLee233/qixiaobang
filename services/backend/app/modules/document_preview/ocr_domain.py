"""长扫描件的页序、检查点和回执规则。没有数据库连接，也不加载模型。"""

from datetime import UTC, datetime
import hashlib
import json
from typing import Any

from app.providers.adapters.local_document import LocalBlock
from app.providers.adapters.local_ocr import LONG_OCR_VERSION, MAX_LONG_OCR_PAGES, OcrParseError
from app.providers.adapters.local_pdf import MAX_BLOCKS, MAX_TEXT_BYTES
from .application import assemble

RECOVERABLE = {
    "ocr_timeout",
    "ocr_busy",
    "ocr_runtime_unavailable",
    "ocr_interrupted",
    "ocr_budget_exhausted",
    "ocr_service_unavailable",
}
MAX_ATTEMPTS = 3
MAX_DRAFTS = 3
LEASE_SECONDS = 90
LIFETIME_HOURS = 24


def aware(value: datetime) -> datetime:
    """PostgreSQL 使用带时区 UTC，SQLite 夹具读出的无时区时间也按 UTC 解释。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def checkpoint(source_digest: str, parser: str, pages: int, done: int, rows: list[dict[str, str]]) -> str:
    """绑定源字节、页数、识别版本与完整有序段落，便于发现中间结果损坏或串页。"""
    raw = json.dumps(
        [source_digest, parser, pages, done, rows], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def append_page(
    previous: list[dict[str, str]], done: int, expected: int, total: int, blocks: tuple[LocalBlock, ...]
) -> list[dict[str, str]]:
    """只允许严格相邻的下一页。累计按入库换行计量，超限不保留前缀冒充成功。"""
    if (
        type(total) is not int
        or not done < total <= MAX_LONG_OCR_PAGES
        or expected not in (0, total)
        or not blocks
    ):
        raise OcrParseError("ocr_invalid")
    if len(previous) + len(blocks) > MAX_BLOCKS:
        raise OcrParseError("ocr_limit_exceeded")
    result = previous.copy()
    for number, block in enumerate(blocks, 1):
        if (
            block.locator != f"page:{done + 1};paragraph:{number}"
            or not block.content.strip()
            or "\ufffd" in block.content
            or any(ord(c) < 32 or ord(c) == 127 for c in block.content)
        ):
            raise OcrParseError("ocr_invalid")
        result.append({"locator": block.locator, "content": block.content})
    if len("\n".join(b["content"] for b in result).encode("utf-8")) > MAX_TEXT_BYTES:
        raise OcrParseError("ocr_limit_exceeded")
    return result


def complete_preview(
    file_id: str, blocks: list[dict[str, str]], parser: str = LONG_OCR_VERSION
) -> dict[str, Any]:
    """异步预览独立版本，禁止混用同步文字层或短件 OCR 的确认凭据。"""
    return assemble(file_id, 1, parser, blocks)
