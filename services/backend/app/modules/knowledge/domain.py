"""纯规则：验证已确认 TXT/MD 文本、生成可定位分块与中文关键词。

材料仅作为证据数据，绝不执行其中的指令。SHA-256 只用于材料一致性与引用
失效核对，不代表内容真实性、授权证明或向量相似度。这里不依赖数据库和网络。
"""

from dataclasses import dataclass
import hashlib
import re

MAX_BYTES = 200 * 1024
CHUNK_SIZE = 1200
OVERLAP = 120
MAX_CHUNKS = 300
MAX_RESULTS = 8
MAX_RESULT_CHARS = 6000


@dataclass
class KnowledgeError(Exception):
    status: int
    code: str
    message: str


def require(condition: bool, status: int, code: str, message: str) -> None:
    if not condition:
        raise KnowledgeError(status, code, message)


def utf8_size(value: str) -> int:
    """拒绝孤立代理字符，不能以替换编码悄悄改变来源和散列。"""
    try:
        return len(value.encode("utf-8", errors="strict"))
    except UnicodeEncodeError:
        raise KnowledgeError(422, "invalid_text", "材料必须是有效 UTF-8 文本") from None


def validate_material(title: str, content: str, kind: str, scope: str) -> None:
    require(
        isinstance(title, str) and 0 < len(title) <= 120 and bool(title.strip()),
        422,
        "invalid_title",
        "标题须为 1 至 120 字",
    )
    require(isinstance(content, str) and bool(content.strip()), 422, "invalid_text", "请填写已确认的文本材料")
    require(
        kind in {"txt", "md"} and scope in {"private", "company"},
        422,
        "invalid_material",
        "仅支持明确范围的 TXT/MD 文本",
    )
    utf8_size(title)
    require(
        utf8_size(content) <= MAX_BYTES and "\x00" not in content,
        422,
        "material_too_large",
        "文本须为有效 UTF-8 且不超过 200 KiB，不得含空字符",
    )


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Block:
    ordinal: int
    text: str
    locator: str
    fingerprint: str


def chunks(content: str) -> list[Block]:
    """保留原文，不规范化换行；字符偏移为零起点、右端不含，行号从 1 开始。

    每块最多 1200 个 Unicode 码点，相邻块重叠 120 个；不使用字节切割而损坏
    中文。独立验证块数上限，未来修改字节预算也不会绕过每文档 300 块护栏。
    """
    result: list[Block] = []
    start = 0
    while start < len(content):
        end = min(start + CHUNK_SIZE, len(content))
        text = content[start:end]
        first_line = content.count("\n", 0, start) + 1
        last_line = content.count("\n", 0, end - 1) + 1
        result.append(
            Block(
                len(result) + 1,
                text,
                f"chars:{start}-{end};lines:{first_line}-{last_line};chunk:{len(result) + 1}",
                fingerprint(text),
            )
        )
        require(len(result) <= MAX_CHUNKS, 422, "too_many_chunks", "材料分段超过 300 块，请缩短材料")
        if end == len(content):
            break
        start = end - OVERLAP
    return result


def query_terms(query: str) -> list[str]:
    """确定性的中文双字片段/英文词匹配，不依赖外部分词、embedding 或模型。

    最多 200 字、32 项关键词，限制 SQL 表达式大小；标点和 SQL 通配符不是检索词。
    全词在前，中文相邻双字补充召回；单字中文仍可显式查询。
    """
    require(
        isinstance(query, str) and 0 < len(query) <= 200 and bool(query.strip()),
        422,
        "invalid_query",
        "检索词须为 1 至 200 字",
    )
    utf8_size(query)
    tokens = re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_-]*", query.lower())
    candidates = list(tokens)
    for token in tokens:
        if re.fullmatch(r"[\u3400-\u9fff]+", token):
            candidates.extend(token[i : i + 2] for i in range(len(token) - 1))
    return list(dict.fromkeys(candidates))[:32]
