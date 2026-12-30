"""静态经营工作簿 → 可核对的逐行摘录；由预览和确认共同调用。

解析仅消费已获授权的字节，不接收文件路径、SQL 会话、厂商接口或凭据。
包层确认工作表顺序和 XML 边界；此层保留真实列坐标、表名及行序。任一表
不完整就拒绝整本，不能跳过错误行或把未经重算的公式缓存当成有效经营事实。
"""

from datetime import datetime
import json
import re
from xml.etree.ElementTree import Element

from app.providers.common import ErrorCode, ProviderError, check

from .local_document import LocalBlock
from .local_table import MAX_COLUMNS, MAX_RECORDS, MAX_RENDERED_BYTES, MAX_SOURCE_BYTES
from .xlsx_package import MAIN, read_workbook

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLSX_VERSION = "local-xlsx-v1"
_ADDRESS = re.compile(r"([A-Z]{1,2})([1-9][0-9]{0,6})")
_NUMERIC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_ESCAPE = re.compile(r"_x([0-9a-fA-F]{4})_")
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufeff\ufffe\uffff]")


def _string(container: Element) -> str:
    """共享字符串与内联字符串共用规则。富文本按 run 顺序拼接，不收录拼音标注。

    Office 的 _xHHHH_ 转义只解码一次，避免把转义过的字面内容再次解释。
    只读取文字，不拼接样式/批注。输出必须可无损写入 UTF-8 JSON。
    """
    parts: list[str] = []
    plain = container.find(MAIN + "t") is not None
    for child in container:
        if child.tag in {MAIN + "rPh", MAIN + "phoneticPr"}:
            continue
        if child.tag == MAIN + "r":
            check(not plain)
            texts = child.findall(MAIN + "t")
            check(len(texts) == 1 and all(n.tag in {MAIN + "rPr", MAIN + "t"} for n in child))
            text = texts[0]
        else:
            check(child.tag == MAIN + "t" and not parts)
            text = child
        check(len(text) == 0)
        parts.append(text.text or "")
    value = _ESCAPE.sub(lambda match: chr(int(match[1], 16)), "".join(parts))
    check(len(value) <= 32767 and not _INVALID.search(value))
    return value


def _strings(root: Element | None) -> list[str]:
    """共享表下标从 0 开始；按实际节点读取，不按不受信任的 count 预分配。"""
    if root is None:
        return []
    result = []
    for item in root:
        if item.tag == MAIN + "extLst":
            continue
        check(item.tag == MAIN + "si")
        result.append(_string(item))
    return result


def _value(cell: Element, strings: list[str]) -> str:
    """取静态存值。数值不转浮点、不推测单位；自定义显示格式不作为数据。

    每格只容许一个值节点，因而公式与其缓存、错误、未知载荷均不会混入。
    缺值与空文本保留为空串。索引、数值长度先受限，再作转换，避免异常带出原文。
    """
    kind = cell.get("t", "n")
    check(kind in {"s", "inlineStr", "n", "b", "d", "str"})
    if not len(cell):
        check(kind in {"inlineStr", "n", "str"})
        return ""
    check(len(cell) == 1)
    child = cell[0]
    if kind == "inlineStr":
        check(child.tag == MAIN + "is")
        return _string(child)
    check(child.tag == MAIN + "v" and not len(child))
    raw = child.text or ""
    if kind == "s":
        check(re.fullmatch(r"[0-9]{1,8}", raw) is not None and int(raw) < len(strings))
        return strings[int(raw)]
    if kind == "b":
        check(raw in {"0", "1"})
        return "TRUE" if raw == "1" else "FALSE"
    if kind == "d":
        # 显式 ISO 日期不转换时区，样式化数字日期仍按原始序列值展示。
        check(10 <= len(raw) <= 40 and re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(T|$)", raw) is not None)
        try:
            datetime.fromisoformat(raw)
        except ValueError:
            raise ProviderError(ErrorCode.INVALID_REQUEST) from None
    elif kind == "n" and raw:
        check(len(raw) <= 128 and _NUMERIC.fullmatch(raw) is not None)
    elif kind == "str":
        check(len(raw) <= 32767 and not _INVALID.search(raw))
    return raw


def _rows(sheet: Element) -> Element:
    """拒绝无法按可见矩形解释的内容，不用 dimension 推算或扩充实际记录。"""
    # 不从扩展或兼容分支中选择某一份数据。不能只读第一份 sheetData，
    # 丢弃另一份表体，或者让备用分支的公式结果改变用户所见的含义。
    for node in sheet.iter():
        check(node.tag not in {MAIN + "mergeCells", MAIN + "hyperlinks", MAIN + "f"})
        check(node.tag != "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent")
    for node in sheet:
        if node.tag == MAIN + "sheetFormatPr":
            check(node.get("zeroHeight", "0") in {"0", "false"})
            check(_positive_size(node.get("defaultRowHeight", "1")))
            check(_positive_size(node.get("defaultColWidth", "1")))
        if node.tag == MAIN + "cols":
            for col in node:
                check(col.tag == MAIN + "col" and col.get("hidden", "0") in {"0", "false"})
                check(_positive_size(col.get("width", "1")))
    sections = list(sheet.iter(MAIN + "sheetData"))
    check(len(sections) == 1 and sections[0] in sheet and 2 <= len(sections[0]) <= MAX_RECORDS + 1)
    return sections[0]


def _positive_size(value: str) -> bool:
    """高度或列宽为零也可能隐藏数据；只接受有界正数，排除 NaN/Infinity。"""
    return len(value) <= 32 and _NUMERIC.fullmatch(value) is not None and 0 < float(value) < float("inf")


def _fields(row: Element, number: int, width: int, strings: list[str]) -> list[str]:
    """按 A1 坐标还原缺列。重复、逆序、错行或超出表头的单元格均不可猜测归属。"""
    check(row.tag == MAIN + "row" and row.get("r") == str(number))
    check(row.get("hidden", "0") in {"0", "false"} and _positive_size(row.get("ht", "1")))
    fields: list[str] = []
    for cell in row:
        match = _ADDRESS.fullmatch(cell.get("r", ""))
        if cell.tag != MAIN + "c" or match is None or match[2] != str(number):
            raise ProviderError(ErrorCode.INVALID_REQUEST)
        position = 0
        for letter in match[1]:
            position = position * 26 + ord(letter) - ord("A") + 1
        check(len(fields) < position <= width)
        fields.extend([""] * (position - len(fields) - 1))
        fields.append(_value(cell, strings))
    check(any(value.strip() for value in fields))
    if number != 1:
        fields.extend([""] * (width - len(fields)))
    return fields


def parse_workbook(data: bytes) -> tuple[LocalBlock, ...]:
    """整本共用条数和 UTF-8 预算，预览与确认使用相同顺序和紧凑 JSON。

    表名写进正文，避免进入知识库后不同表的同名字段混淆。定位只存表序和
    原行号；来源指纹及事务归上层。共享字符串可重复引用，序列化前先用字符
    数作下界，序列化后再核算转义、字段名、表名、标点及行间 LF 的真实字节。
    """
    check(isinstance(data, bytes) and 0 < len(data) <= MAX_SOURCE_BYTES)
    workbook = read_workbook(data)
    strings = _strings(workbook.shared_strings)
    blocks: list[LocalBlock] = []
    size = 0
    for index, (name, sheet) in enumerate(workbook.sheets, 1):
        rows = _rows(sheet)
        check(len(blocks) + len(rows) - 1 <= MAX_RECORDS)
        headers = [s.strip() for s in _fields(rows[0], 1, MAX_COLUMNS, strings)]
        check(len(headers) >= 2 and len(set(headers)) == len(headers))
        check(all(key and not re.search(r"[\t\r\n]", key) for key in headers))
        header_length = sum(map(len, headers))
        for number, row in enumerate(rows[1:], 2):
            fields = _fields(row, number, len(headers), strings)
            check(size + header_length + sum(map(len, fields)) <= MAX_RENDERED_BYTES)
            content = json.dumps(
                {"sheet": name, "values": dict(zip(headers, fields, strict=True))},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            size += len(content.encode("utf-8")) + int(bool(blocks))
            check(size <= MAX_RENDERED_BYTES)
            blocks.append(LocalBlock(f"sheet:{index};row:{number}", content))
    check(bool(blocks))
    return tuple(blocks)
