"""本地文本/DOCX解析；只接调用方已授权的字节，不访问磁盘或网络。

不解释宏、图片、外部关系或嵌入对象，不执行材料指令。DOCX只保证段落定位，
不虚构排版页码；本适配器不负责入库，调用方仍须绑定文件版本并核对删除。
压缩目录、解压字节、XML与输出各有上限，失败不返回半份解析结果。
"""

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import PurePosixPath
import stat
from xml.etree import ElementTree
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from app.providers.common import ErrorCode, ProviderError

MAX_SOURCE_BYTES = 10 * 1024 * 1024
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_TEXT_CHARS = 200 * 1024
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(frozen=True)
class LocalBlock:
    """逻辑定位不是实体页码；正文不进入对象repr，避免异常/调试泄露材料。"""

    locator: str
    content: str = field(repr=False)


def _fail() -> None:
    raise ProviderError(ErrorCode.INVALID_REQUEST)


def parse_bytes(data: bytes, media_type: str) -> tuple[LocalBlock, ...]:
    """解析有界内容，不尝试猜编码或类型，不在失败时自动转发云解析。

    调用方持有来源/版本和授权；返回值不具有来源权限。纯文本只接受UTF-8，
    DOCX只读word/document.xml且从不解压到文件系统；不支持旧二进制DOC/PDF。
    """
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_SOURCE_BYTES:
        _fail()
    try:
        if media_type in {"text/plain", "text/markdown"}:
            content = data.decode("utf-8-sig", errors="strict")
            if "\x00" in content or len(content) > MAX_TEXT_CHARS:
                _fail()
            return tuple(
                LocalBlock(f"line:{number}", line)
                for number, line in enumerate(content.splitlines(), 1)
                if line.strip()
            )
        if media_type != DOCX_TYPE:
            raise ProviderError(ErrorCode.UNSUPPORTED)
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if len(entries) > 1024 or len(set(names)) != len(names):
                _fail()
            total = 0
            for entry in entries:
                path = PurePosixPath(entry.filename)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or chr(92) in entry.orig_filename
                    or ":" in entry.filename
                    or entry.flag_bits & 1
                    or stat.S_ISLNK(entry.external_attr >> 16)
                    or entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                ):
                    _fail()
                total += entry.file_size
                if total > 32 * 1024 * 1024 or entry.file_size > max(1, entry.compress_size) * 200:
                    _fail()
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                _fail()
            target = archive.getinfo("word/document.xml")
            if target.file_size > MAX_XML_BYTES:
                _fail()
            with archive.open(target) as source:
                xml = source.read(MAX_XML_BYTES + 1)
            if len(xml) > MAX_XML_BYTES:
                _fail()
            # 先严格UTF-8解码，阻止UTF-16等编码隐藏DTD标记；不执行实体定义。
            text = xml.decode("utf-8-sig", errors="strict")
            if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
                _fail()
            document = ElementTree.fromstring(text)
            if document.tag != _WORD + "document":
                _fail()
            result = []
            size = 0
            for number, paragraph in enumerate(document.iter(_WORD + "p"), 1):
                parts = []
                for node in paragraph.iter():
                    if node.tag == _WORD + "t":
                        parts.append(node.text or "")
                    elif node.tag == _WORD + "tab":
                        parts.append("\t")
                    elif node.tag in {_WORD + "br", _WORD + "cr"}:
                        parts.append("\n")
                content = "".join(parts)
                size += len(content)
                if size > MAX_TEXT_CHARS or number > 10000:
                    _fail()
                if content.strip():
                    result.append(LocalBlock(f"paragraph:{number}", content))
            return tuple(result)
    except (UnicodeError, BadZipFile, ElementTree.ParseError, KeyError, RuntimeError, zlib.error):
        raise ProviderError(ErrorCode.INVALID_REQUEST) from None
