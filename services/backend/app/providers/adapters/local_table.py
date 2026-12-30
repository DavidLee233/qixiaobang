"""本地经营表格解析。输入是已授权读取的原始字节，输出仅供预览和确认时复算。

无磁盘、网络、数据库或进程级解析设置。按扩展名确定分隔符，不嗅探样本，
不推断数字、日期、公式或链接，不执行任何单元格。失败不返回部分数据或正文。
"""

from collections.abc import Iterator
import json
import re
from typing import NoReturn

from app.providers.common import ErrorCode, ProviderError

from .local_document import LocalBlock

TABLE_VERSION = "local-table-v1"
TABLE_TYPES = {"text/csv": ",", "text/tab-separated-values": "\t"}
MAX_SOURCE_BYTES = 1024 * 1024
MAX_RENDERED_BYTES = 200 * 1024
MAX_COLUMNS = 64
MAX_RECORDS = 2048


def _reject() -> NoReturn:
    raise ProviderError(ErrorCode.INVALID_REQUEST) from None


def _records(text: str, delimiter: str) -> Iterator[list[str]]:
    """只允许整格引号和双引号转义。逐格扫描，避免超宽行先分配大量字符串。

    引号内保留原换行；外部 CR、LF、CRLF 都只结束一个逻辑记录。末尾分隔符
    产生空格值，末尾换行不额外生成空行。未闭合、裸引号或闭引号后杂字均拒绝。
    """
    boundary = re.compile(r'["\r\n' + re.escape(delimiter) + "]")
    start = 0
    row: list[str] = []
    while True:
        if len(row) >= MAX_COLUMNS:
            _reject()
        if text.startswith('"', start):
            end = start + 1
            while True:
                end = text.find('"', end)
                if end < 0:
                    _reject()
                if not text.startswith('""', end):
                    break
                end += 2
            row.append(text[start + 1 : end].replace('""', '"'))
            end += 1
        else:
            match = boundary.search(text, start)
            end = match.start() if match else len(text)
            row.append(text[start:end])
        if end == len(text):
            yield row
            return
        start = end + 1
        if text[end] == delimiter:
            continue
        if text[end] not in "\r\n":
            _reject()
        yield row
        row = []
        if text.startswith("\r\n", end):
            start += 1
        if start == len(text):
            return


def parse_table(data: bytes, media_type: str) -> tuple[LocalBlock, ...]:
    """表头只用作键，逻辑行号从 2 开始。按入库正文（含行间 LF）累计字节。

    表头在每条记录中重复，源文件很小也可能膨胀；每行编码后立即限量。
    已确认内容与预览保持同序、同值，保证指纹和来源字符偏移可重建。
    """
    delimiter = TABLE_TYPES.get(media_type)
    if not delimiter or not isinstance(data, bytes) or not 0 < len(data) <= MAX_SOURCE_BYTES:
        _reject()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        _reject()
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]", text):
        _reject()
    rows = _records(text, delimiter)
    header = [name.strip() for name in next(rows)]
    if (
        len(header) < 2
        or len(set(header)) != len(header)
        or any(not name or re.search(r"[\t\r\n]", name) for name in header)
    ):
        _reject()
    blocks: list[LocalBlock] = []
    size = 0
    for number, fields in enumerate(rows, 2):
        if len(blocks) >= MAX_RECORDS or len(fields) != len(header) or not any(x.strip() for x in fields):
            _reject()
        content = json.dumps(
            dict(zip(header, fields, strict=True)), ensure_ascii=False, separators=(",", ":")
        )
        size += len(content.encode("utf-8")) + int(bool(blocks))
        if size > MAX_RENDERED_BYTES:
            _reject()
        blocks.append(LocalBlock(f"row:{number}", content))
    if not blocks:
        _reject()
    return tuple(blocks)
