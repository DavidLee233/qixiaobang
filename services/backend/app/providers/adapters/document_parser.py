"""本地文档解析分派；媒体由本人已完成文件确定，不由客户端指定解析器。

PDF单独受限进程，原TXT/MD/DOCX纯CPU路径保持；任何失败都不回退云端。
版本绑定实际算法及依赖，修改解析结果规则时须更新版本并让用户重新预览。
"""

from .local_document import LocalBlock, parse_bytes as parse_local
from .local_pdf import PDF_VERSION, parse_pdf
from .local_table import TABLE_TYPES, TABLE_VERSION, parse_table
from .local_xlsx import XLSX_TYPE, XLSX_VERSION, parse_workbook


def parser_version(media_type: str) -> str:
    if media_type == XLSX_TYPE:
        return XLSX_VERSION
    if media_type in TABLE_TYPES:
        return TABLE_VERSION
    return PDF_VERSION if media_type == "application/pdf" else "local-document-v1"


def parse_bytes(data: bytes, media_type: str) -> tuple[LocalBlock, ...]:
    if media_type == XLSX_TYPE:
        return parse_workbook(data)
    if media_type in TABLE_TYPES:
        return parse_table(data, media_type)
    return parse_pdf(data) if media_type == "application/pdf" else parse_local(data, media_type)
