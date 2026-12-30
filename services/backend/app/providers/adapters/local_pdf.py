"""本地 PDF 文本提取端口；只接已授权字节，不接路径、URL、密码或云回退。

解析器在独立子进程内运行，CPU、内存、页数、正文和并发均有界；异常不含
正文或第三方堆栈。来源/版本/入库授权与事务仍由调用方负责，本文只产出预览。
隔离是资源护栏，不是运行不可信代码的沙箱；PDF动作、附件、脚本均不执行。
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import BoundedSemaphore
from typing import Any

from app.providers.common import ErrorCode, ProviderError
from .local_document import LocalBlock, MAX_SOURCE_BYTES

PDF_VERSION = "local-pdf-pypdf-7.4.2-v1"
MAX_PAGES = 80
MAX_BLOCKS = 2048
MAX_TEXT_BYTES = 200 * 1024
MAX_RESULT_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 12
_SLOTS = BoundedSemaphore(2)
_HEADER = re.compile(rb"%PDF-(?:1\.[0-7]|2\.0)(?:\r|\n)")
_LOCATION = re.compile(r"page:([1-9][0-9]*);paragraph:([1-9][0-9]*)")
_ERRORS = {
    "pdf_password_protected": "暂不支持加密或受密码保护的 PDF，请提供已授权的未加密副本。",
    "pdf_page_without_text": "PDF 含未提取到文字的页面，未交付部分结果；请核对扫描页、空白页或文字编码。当前不自动执行 OCR。",
    "pdf_limit_exceeded": "PDF 超过本地解析上限，请拆分为最多80页、2048段且正文不超过200 KiB的文件。",
    "pdf_invalid": "PDF 无法完整解析，请核对文件是否损坏或使用受支持的文本编码。",
    "pdf_runtime_unavailable": "本地 PDF 解析组件或资源限制未就绪，请联系管理员更新服务版本。",
    "pdf_timeout": "PDF 本地解析超时，未保存结果；请拆分文件后重试。",
    "pdf_busy": "本地 PDF 解析繁忙，请稍后手动重试。",
}


class PdfParseError(ProviderError):
    """固定应用错误；reason只取本地枚举，不能把工作进程载荷直接回显。"""

    def __init__(self, reason: str):
        self.reason = reason if reason in _ERRORS else "pdf_invalid"
        super().__init__(ErrorCode.INVALID_REQUEST)

    @property
    def explanation(self) -> str:
        return _ERRORS[self.reason]


def parse_pdf(data: bytes) -> tuple[LocalBlock, ...]:
    """每次重新提取同一不可变源；成功才返回完整文字，不保存临时文件。

    子进程仅接stdin字节，继承环境被清空，不传数据库/密钥/域名配置；超时
    subprocess.run会杀死并等待子进程。并发槽不排无限队，失败不自动重投。
    """
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_SOURCE_BYTES or not _HEADER.match(data):
        raise PdfParseError("pdf_invalid")
    if not _SLOTS.acquire(blocking=False):
        raise PdfParseError("pdf_busy")
    try:
        environment = {"SYSTEMROOT": os.environ["SYSTEMROOT"]} if "SYSTEMROOT" in os.environ else {}
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).with_name("pdf_worker.py"))],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=TIMEOUT_SECONDS,
                env=environment,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired:
            raise PdfParseError("pdf_timeout") from None
        except OSError:
            raise PdfParseError("pdf_runtime_unavailable") from None
        if result.returncode != 0 or not 0 < len(result.stdout) <= MAX_RESULT_BYTES:
            raise PdfParseError("pdf_invalid")
        try:
            payload = json.loads(result.stdout.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise PdfParseError("pdf_invalid") from None
        return _blocks(payload)
    finally:
        _SLOTS.release()


def _blocks(
    payload: Any, *, version: str = PDF_VERSION, max_pages: int = MAX_PAGES
) -> tuple[LocalBlock, ...]:
    """复核工作进程协议、严格计量和页序，不把半份/损坏响应当作可确认预览。"""
    if not isinstance(payload, dict):
        raise PdfParseError("pdf_invalid")
    if "error" in payload:
        error = payload["error"]
        raise PdfParseError(error if isinstance(error, str) else "pdf_invalid")
    rows, pages = payload.get("blocks"), payload.get("pages")
    if (
        payload.get("parser_version") != version
        or type(pages) is not int
        or not 1 <= pages <= max_pages
        or not isinstance(rows, list)
        or not 1 <= len(rows) <= MAX_BLOCKS
    ):
        raise PdfParseError("pdf_invalid")
    blocks: list[LocalBlock] = []
    previous_page, previous_paragraph, total = 0, 0, 0
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("locator"), str) or len(row["locator"]) > 64:
            raise PdfParseError("pdf_invalid")
        location = _LOCATION.fullmatch(row["locator"])
        content = row.get("content")
        if (
            location is None
            or not isinstance(content, str)
            or not content.strip()
            or "\ufffd" in content
            or any((ord(char) < 32 and char not in "\n\t") or ord(char) == 127 for char in content)
        ):
            raise PdfParseError("pdf_invalid")
        page, paragraph = map(int, location.groups())
        if (
            not (
                (page == previous_page and paragraph == previous_paragraph + 1)
                or (page == previous_page + 1 and paragraph == 1)
            )
            or page > pages
        ):
            raise PdfParseError("pdf_invalid")
        try:
            total += len(content.encode("utf-8")) + (1 if blocks else 0)
        except UnicodeError:
            raise PdfParseError("pdf_invalid") from None
        if total > MAX_TEXT_BYTES:
            raise PdfParseError("pdf_limit_exceeded")
        blocks.append(LocalBlock(row["locator"], content))
        previous_page, previous_paragraph = page, paragraph
    if previous_page != pages:
        raise PdfParseError("pdf_invalid")
    return tuple(blocks)
