"""本地 XLSX 容器读取。只接收上层已授权的字节，在内存中检查整本后交出 XML 根。

预览与确认分别重新读取，不缓存跨请求的可变树。没有磁盘解压、外部资源加载、
数据库事务或重试。单元格业务约束、正文预算与最终入库由调用方统一执行。
"""

from dataclasses import dataclass, field
from io import BytesIO
import re
import stat
import struct
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo
import zlib

from app.providers.common import ErrorCode, ProviderError, check

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_MANIFEST = "[Content_Types].xml"
_MAX_SOURCE = 1024 * 1024
_MAX_PART = 4 * _MAX_SOURCE
_MAX_EXPANDED = 8 * _MAX_SOURCE


@dataclass(frozen=True, slots=True)
class Workbook:
    """外层顺序固定，树归本次调用独占。避免调试输出泄露表名或原文。"""

    sheets: tuple[tuple[str, ET.Element], ...] = field(repr=False)
    shared_strings: ET.Element | None = field(repr=False)


def _path(name: str) -> str:
    """统一校验 ZIP 名、清单路径和关系路径。拒绝 URI 转义、盘符和路径别名。"""
    check(0 < len(name) <= 256 and not re.search(r"[:\\%?#\x00-\x1f\x7f]", name))
    check(
        all(
            segment and segment == segment.strip() and not segment.endswith(".")
            for segment in name.split("/")
        )
    )
    return name


def _target(source: str, target: str) -> str:
    """绝对 Target 从包根开始；相对 Target 从来源部件所在目录开始，绝不按 .rels 所在目录解析。"""
    if target.startswith("/"):
        return _path(target[1:])
    base = source.split("/")[:-1]
    # 例如工作表引用 ../tables/table1.xml。只允许在已有的包内父目录中逐级回退。
    while target.startswith("../"):
        check(bool(base))
        base.pop()
        target = target[3:]
    return _path("/".join([*base, target]))


def _inflate(data: bytes, archive: ZipFile, item: ZipInfo) -> bytes:
    """先让 zipfile 核对本地文件名和区域重叠，再验证真实流终点。

    ZipExtFile 会按目录声明截断输出。这里限制原始 DEFLATE 最多多解一个字节，
    防止低报大小的合法 XML 前缀掩盖尾部，也防止解压后才发现已超出内存预算。
    """
    with archive.open(item):
        flags, method, crc, packed, size, names, extra = struct.unpack_from(
            "<HH4xIIIHH", data, item.header_offset + 6
        )
        check(flags == item.flag_bits and method == item.compress_type)
        # 流式 ZIP 可在数据之后才写 CRC 和长度，仍须实际解压并与中央目录核对。
        if not flags & 8:
            check((crc, packed, size) == (item.CRC, item.compress_size, item.file_size))
        start = item.header_offset + 30 + names + extra
        payload = data[start : start + item.compress_size]
        if method == ZIP_DEFLATED:
            stream = zlib.decompressobj(-zlib.MAX_WBITS)
            payload = stream.decompress(payload, item.file_size + 1)
            check(stream.eof and not stream.unused_data)
        check(len(payload) == item.file_size and zlib.crc32(payload) == item.CRC)
        return payload


class _Tree(ET.TreeBuilder):
    """限制树深、节点与属性数量。仅限制 XML 字节仍可能被大量微小节点耗尽内存。"""

    def __init__(self, remaining: int) -> None:
        super().__init__()
        self.depth = 0
        self.remaining = remaining

    def start_ns(self, prefix: str, uri: str) -> None:
        # 同一命名空间会展开到大量标签或属性名中，需在展开前限制其长度。
        check(len(uri) <= 512)

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        self.depth += 1
        self.remaining -= 1 + len(attrs)
        check(self.depth <= 64 and self.remaining >= 0 and len(attrs) <= 128)
        return super().start(tag, attrs)

    def end(self, tag: str) -> ET.Element:
        self.depth -= 1
        return super().end(tag)


def _xml(payload: bytes, tree: _Tree) -> ET.Element:
    """先严格解码，拒绝伪装成 UTF-8 的 UTF-16、其他编码声明与实体定义。"""
    text = payload.decode("utf-8-sig")
    check(
        not text.startswith("\ufeff")
        and "\x00" not in text
        and "<!DOCTYPE" not in text
        and "<!ENTITY" not in text
    )
    declaration = re.match(r"""<\?xml\s+[^?]*encoding\s*=\s*["']([^"']+)""", text)
    if declaration:
        check(declaration[1].lower() == "utf-8")
    return ET.fromstring(text, parser=ET.XMLParser(target=tree))


def _unpack(data: bytes) -> dict[str, ET.Element]:
    """在打开任意成员前核算整包预算，连未引用的成员也必须通过路径和 XML 检查。"""
    check(isinstance(data, bytes) and 0 < len(data) <= _MAX_SOURCE and data.startswith(b"PK\x03\x04"))
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        check(0 < len(entries) <= 128)
        names: set[str] = set()
        expanded = 0
        for item in entries:
            name = _path(item.orig_filename.removesuffix("/")).casefold()
            check(name not in names and item.filename == item.orig_filename)
            names.add(name)
            check(stat.S_IFMT(item.external_attr >> 16) in {0, stat.S_IFREG, stat.S_IFDIR})
            check(item.compress_type in {ZIP_STORED, ZIP_DEFLATED} and not item.flag_bits & ~0x80E)
            expanded += item.file_size
            check(item.file_size <= min(_MAX_PART, item.compress_size * 200) and expanded <= _MAX_EXPANDED)
            if item.is_dir():
                check(item.file_size == 0)
            else:
                check(name.endswith((".xml", ".rels")))
        # 所有树同时驻留，按整本累计节点和属性，禁止拆成多张表反复使用同一限额。
        remaining = 200_000
        parts: dict[str, ET.Element] = {}
        for item in entries:
            payload = _inflate(data, archive, item)
            if not item.is_dir():
                tree = _Tree(remaining)
                parts[item.filename] = _xml(payload, tree)
                remaining = tree.remaining
        return parts


# 关系类型、内容类型和根节点须三者一致。只接收普通工作簿及常用的本地元数据，
# 不接受宏工作簿、VBA、外部链接、连接、嵌入对象或以其他后缀伪装的活动内容。
_OPEN = "application/vnd.openxmlformats-officedocument."
_SHEET = _OPEN + "spreadsheetml."
_OFFICE = "{http://schemas.openxmlformats.org/officeDocument/2006/"
_BOOK = _DOC + "/officeDocument"
_PAGE = _DOC + "/worksheet"
_STRINGS = _DOC + "/sharedStrings"
_TABLE = _DOC + "/table"
_ROOT_LINKS = {
    _BOOK: (_SHEET + "sheet.main+xml", MAIN + "workbook"),
    _PACKAGE + "/metadata/core-properties": (
        "application/vnd.openxmlformats-package.core-properties+xml",
        "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties",
    ),
    _DOC + "/extended-properties": (
        _OPEN + "extended-properties+xml",
        _OFFICE + "extended-properties}Properties",
    ),
    _DOC + "/custom-properties": (_OPEN + "custom-properties+xml", _OFFICE + "custom-properties}Properties"),
}
_BOOK_LINKS = {
    _PAGE: (_SHEET + "worksheet+xml", MAIN + "worksheet"),
    _STRINGS: (_SHEET + "sharedStrings+xml", MAIN + "sst"),
    _DOC + "/styles": (_SHEET + "styles+xml", MAIN + "styleSheet"),
    _DOC + "/theme": (_OPEN + "theme+xml", "{http://schemas.openxmlformats.org/drawingml/2006/main}theme"),
}
_PAGE_LINKS = {_TABLE: (_SHEET + "table+xml", MAIN + "table")}
_RELS_TYPE = "application/vnd.openxmlformats-package.relationships+xml"


def _content_types(parts: dict[str, ET.Element]) -> dict[str, str]:
    """解析包清单。覆盖项必须指向现存部件，不允许重复声明或为未使用的宏预留类型。"""
    root = parts.pop(_MANIFEST)
    check(root.tag == _TYPES + "Types")
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    valid_types = {mime for links in (_ROOT_LINKS, _BOOK_LINKS, _PAGE_LINKS) for mime, _ in links.values()}
    for node in root:
        mime = node.attrib["ContentType"]
        check(len(node) == 0 and (mime in valid_types or mime in {_RELS_TYPE, "application/xml"}))
        if node.tag == _TYPES + "Default":
            ext = node.attrib["Extension"].lower()
            check(ext in {"xml", "rels"} and ext not in defaults)
            defaults[ext] = mime
        else:
            part = node.attrib["PartName"]
            check(node.tag == _TYPES + "Override" and part.startswith("/"))
            name = _path(part[1:])
            check(name in parts and name not in overrides)
            overrides[name] = mime
    return {name: overrides.get(name, defaults.get(name.rsplit(".", 1)[-1].lower(), "")) for name in parts}


@dataclass(frozen=True, slots=True)
class _Part:
    path: str
    root: ET.Element


class _Package:
    """按「包根 → 工作簿 → 工作表」消费部件。每个部件只能归属一次，最终不得有孤立部件。"""

    def __init__(self, data: bytes) -> None:
        self.parts = _unpack(data)
        self.types = _content_types(self.parts)

    def links(self, source: str, allowed: dict[str, tuple[str, str]]) -> dict[str, dict[str, _Part]]:
        """关系 ID 只在来源部件内唯一。禁止外部模式，即使目标看起来像本地路径。"""
        directory, _, file = source.rpartition("/")
        path = (directory + "/" if directory else "") + "_rels/" + file + ".rels"
        result: dict[str, dict[str, _Part]] = {}
        if path not in self.parts:
            return result
        root = self.parts.pop(path)
        check(root.tag == f"{{{_PACKAGE}}}Relationships" and self.types[path] == _RELS_TYPE)
        seen: set[str] = set()
        for rel in root:
            check(rel.tag == f"{{{_PACKAGE}}}Relationship" and len(rel) == 0)
            check(rel.get("TargetMode", "Internal") == "Internal")
            key, kind = rel.attrib["Id"], rel.attrib["Type"]
            check(bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}", key)) and key not in seen)
            seen.add(key)
            mime, tag = allowed[kind]
            target = _target(source, rel.attrib["Target"])
            part = self.parts.pop(target)
            check(self.types[target] == mime and part.tag == tag)
            group = result.setdefault(kind, {})
            check(not group or kind in {_PAGE, _TABLE})
            group[key] = _Part(target, part)
        return result


def _sheets(book: ET.Element, pages: dict[str, _Part]) -> tuple[tuple[str, ET.Element], ...]:
    """表序只取工作簿目录顺序。sheetId 可因删表而跳号，不能用它或 ZIP 顺序替代预览序号。"""
    groups = book.findall(MAIN + "sheets")
    check(len(groups) == 1 and 1 <= len(groups[0]) == len(pages) <= 16)
    check(len(list(book.iter(MAIN + "sheet"))) == len(pages))
    check(
        not any(node.tag in {MAIN + "externalReferences", MAIN + "externalReference"} for node in book.iter())
    )
    result = []
    names: set[str] = set()
    ids: set[int] = set()
    for node in groups[0]:
        check(node.tag == MAIN + "sheet" and len(node) == 0 and node.get("state", "visible") == "visible")
        name = node.attrib["name"]
        # 保留原表名用于定位与正文，只在判重时统一规范形式和大小写。
        key = unicodedata.normalize("NFC", name.strip()).casefold()
        check(bool(key) and key not in names and len(name.encode("utf-16-le")) <= 62)
        check(not name.startswith("'") and not name.endswith("'"))
        check(not re.search(r"[\x00-\x1f\x7f\ufeff\\/:*?\[\]]", name))
        names.add(key)
        number = node.attrib["sheetId"]
        check(bool(re.fullmatch("[0-9]{1,10}", number)) and 0 < int(number) <= 0xFFFFFFFF)
        check(int(number) not in ids)
        ids.add(int(number))
        page = pages.pop(node.attrib[f"{{{_DOC}}}id"])
        result.append((name, page.root))
    return tuple(result)


def _check_tables(page: ET.Element, tables: dict[str, _Part]) -> None:
    """结构化表必须完整关联；计算列和汇总行可仅在 table.xml 保存公式，工作表里仅留旧缓存。"""
    groups = page.findall(MAIN + "tableParts")
    if not groups:
        check(not tables)
        return
    check(len(groups) == 1 and len(groups[0]) == len(tables))
    check(groups[0].get("count", str(len(tables))) == str(len(tables)))
    for reference in groups[0]:
        check(reference.tag == MAIN + "tablePart")
        table = tables.pop(reference.attrib[f"{{{_DOC}}}id"]).root
        check(table.get("tableType", "worksheet") == "worksheet")
        # 扩展命名空间中的同名节点也拒绝，不能凭单元格缺少 f 就认为值可信。
        for node in table.iter():
            check(node.tag.rsplit("}", 1)[-1] not in {"calculatedColumnFormula", "totalsRowFormula"})


def read_workbook(data: bytes) -> Workbook:
    """一次读取整本，成功返回按目录排列的可见表与可选共享字符串根。

    任一关系缺失、类型不符、坏包或坏 XML 都使整次读取失败。底层异常可能含有
    文件名、表名或 XML 片段，只向预览及确认链路返回固定的不可重试错误。
    """
    try:
        package = _Package(data)
        book = next(iter(package.links("", _ROOT_LINKS)[_BOOK].values()))
        links = package.links(book.path, _BOOK_LINKS)
        pages = links[_PAGE]
        for page in pages.values():
            _check_tables(page.root, package.links(page.path, _PAGE_LINKS).get(_TABLE, {}))
        check(not package.parts)
        strings = next(iter(links.get(_STRINGS, {}).values()), None)
        return Workbook(_sheets(book.root, pages), strings.root if strings else None)
    except (
        BadZipFile,
        EOFError,
        KeyError,
        ValueError,
        NotImplementedError,
        ET.ParseError,
        struct.error,
        zlib.error,
    ):
        raise ProviderError(ErrorCode.INVALID_REQUEST) from None
