"""扫描PDF的显式本地OCR端口；不自动降级、下载模型或发送第三方。

输入只为已授权不可变PDF字节，原件和结果均通过管道，不接受用户路径/URL。
独立进程有硬内存/CPU/时间限制，同一父进程的同步和逐页识别共用一个并发槽。
本模块不写知识库；应用用例仍负责范围权限、重新识别、指纹与事务去重。
"""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore

from app.providers.common import ErrorCode, ProviderError
from .local_document import LocalBlock, MAX_SOURCE_BYTES
from .local_pdf import MAX_BLOCKS, MAX_RESULT_BYTES, MAX_TEXT_BYTES, PdfParseError, _HEADER, _blocks

OCR_VERSION = "local-pdf-ocr-ppocr-v1"
MAX_OCR_PAGES = 4
LONG_OCR_VERSION = "local-pdf-ocr-ppocr-async-v1"
MAX_LONG_OCR_PAGES = 32
OCR_TIMEOUT_SECONDS = 25
_SLOTS = BoundedSemaphore(1)
_ERRORS = {
    "ocr_runtime_unavailable": "本地 OCR 组件或模型未就绪，请联系管理员更新服务，不会转云识别。",
    "ocr_busy": "本地 OCR 正忙，请稍后手动重试。",
    "ocr_timeout": "本地 OCR 超时，未保存部分结果；请拆分文件后重试。",
    "ocr_limit_exceeded": "扫描 PDF 超过4页、图像或正文处理上限，请拆分文件后重试。",
    "ocr_no_text": "PDF 至少一页未识别到文字，整份结果未交付，请核对页面清晰度。",
    "ocr_low_confidence": "部分文字识别置信度不足，整份结果未交付，请提供更清晰的扫描件。",
    "ocr_invalid": "PDF 无法完成 OCR，请核对文件是否损坏、加密或存在不支持的内容。",
}


class OcrParseError(ProviderError):
    """固定本地错误枚举；不得返回原文、内部路径、模型内容或任意异常。"""

    def __init__(self, reason: str):
        self.reason = reason if reason in _ERRORS else "ocr_invalid"
        super().__init__(ErrorCode.INVALID_REQUEST)

    @property
    def explanation(self) -> str:
        return _ERRORS[self.reason]


def parse_ocr(data: bytes, media_type: str) -> tuple[LocalBlock, ...]:
    """同步预览仍要求四页以内且每页都有结果，不接受异步任务的单页回执。"""
    payload = _run_worker(data, media_type, page=None)
    try:
        return _blocks(payload, version=OCR_VERSION, max_pages=MAX_OCR_PAGES)
    except PdfParseError as error:
        raise OcrParseError(
            "ocr_limit_exceeded" if error.reason == "pdf_limit_exceeded" else "ocr_invalid"
        ) from None


def parse_ocr_page(data: bytes, media_type: str, page: int) -> tuple[int, tuple[LocalBlock, ...]]:
    """从已授权的完整原件识别一个实体页，返回原件总页数和该页全部段落。

    页号从 1 开始。重试仍读取调用方传入的同一版本字节，不存进度或部分正文。
    异步用例在事务外调用，负责重验来源、合并各页、去重及按 reason 映射提示。
    """
    # None 是内部同步模式，不能由逐页调用误入；布尔值也不能当作第 1 页。
    if type(page) is not int or not 1 <= page <= MAX_LONG_OCR_PAGES:
        raise OcrParseError("ocr_invalid")
    payload = _run_worker(data, media_type, page=page)
    pages, rows = payload.get("pages"), payload.get("blocks")
    if (
        payload.get("parser_version") != LONG_OCR_VERSION
        or type(pages) is not int
        or not page <= pages <= MAX_LONG_OCR_PAGES
        or not isinstance(rows, list)
        or not rows
    ):
        raise OcrParseError("ocr_invalid")
    if len(rows) > MAX_BLOCKS:
        raise OcrParseError("ocr_limit_exceeded")

    # 全文校验器要求从第 1 页开始。这里直接比对原件定位，拒绝错页、混页和
    # 缺段，不把子进程返回的任意页重新编号。按合并段落时的换行计算 UTF-8 字节。
    blocks: list[LocalBlock] = []
    total = 0
    for paragraph, row in enumerate(rows, 1):
        locator = f"page:{page};paragraph:{paragraph}"
        if not isinstance(row, dict) or row.get("locator") != locator:
            raise OcrParseError("ocr_invalid")
        content = row.get("content")
        if (
            not isinstance(content, str)
            or not content.strip()
            or "\ufffd" in content
            or any(ord(char) < 32 or ord(char) == 127 for char in content)
        ):
            raise OcrParseError("ocr_invalid")
        try:
            total += len(content.encode("utf-8")) + (1 if blocks else 0)
        except UnicodeError:
            raise OcrParseError("ocr_invalid") from None
        if total > MAX_TEXT_BYTES:
            raise OcrParseError("ocr_limit_exceeded")
        blocks.append(LocalBlock(locator, content))
    return pages, tuple(blocks)


def render_ocr_page(data: bytes, page: int) -> tuple[int, bytes]:
    """只在显式外部任务使用。一次仅取指定实体页；子进程异常不得降级外发原件。"""
    if type(page) is not int or not 1 <= page <= MAX_LONG_OCR_PAGES:
        raise OcrParseError("ocr_invalid")
    payload = _run_worker(data, "application/pdf", page=page, render_only=True)
    total, encoded = payload.get("pages"), payload.get("png")
    if (
        type(total) is not int
        or not page <= total <= MAX_LONG_OCR_PAGES
        or type(payload.get("page")) is not int
        or payload.get("page") != page
        or not isinstance(encoded, str)
    ):
        raise OcrParseError("ocr_invalid")
    try:
        image = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise OcrParseError("ocr_invalid") from None
    if len(image) > 8 * 1024 * 1024 or not image.startswith(b"\x89PNG\r\n\x1a\n"):
        raise OcrParseError("ocr_invalid")
    return total, image


def _run_worker(
    data: bytes, media_type: str, *, page: int | None, render_only: bool = False
) -> dict[str, object]:
    """共用受限 CPU 进程和错误白名单；父进程不导入渲染库、识别引擎或模型。

    只把校验过的整数页号作为可选参数，原件始终走 stdin。限制线程数且不传凭据，
    超时由 run 杀死并回收子进程。失败也释放并发槽，不在适配器内排队或重投。
    """
    if (
        media_type != "application/pdf"
        or not isinstance(data, bytes)
        or not 0 < len(data) <= MAX_SOURCE_BYTES
        or not _HEADER.match(data)
    ):
        raise OcrParseError("ocr_invalid")
    if not _SLOTS.acquire(blocking=False):
        raise OcrParseError("ocr_busy")
    try:
        command = [sys.executable, "-I", "-B", str(Path(__file__).with_name("ocr_worker.py"))]
        if page is not None:
            command.extend(["--render" if render_only else "--page", str(page)])
        environment = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
        if "SYSTEMROOT" in os.environ:
            environment["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        try:
            result = subprocess.run(
                command,
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=OCR_TIMEOUT_SECONDS,
                env=environment,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired:
            raise OcrParseError("ocr_timeout") from None
        except OSError:
            raise OcrParseError("ocr_runtime_unavailable") from None
        limit = 12 * 1024 * 1024 if render_only else MAX_RESULT_BYTES
        if result.returncode != 0 or not 0 < len(result.stdout) <= limit:
            raise OcrParseError("ocr_invalid")
        try:
            payload = json.loads(result.stdout.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise OcrParseError("ocr_invalid") from None
        if not isinstance(payload, dict):
            raise OcrParseError("ocr_invalid")
        if "error" in payload:
            reason = payload["error"]
            raise OcrParseError(reason if isinstance(reason, str) else "ocr_invalid")
        return payload
    finally:
        _SLOTS.release()
