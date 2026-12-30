"""纯规则提取：不调用模型，不推断未声明的主体、时间、单位或币种。

唯一语法（单行、整条消息）：请记住：<分类>；<键>=<值>。
分类为五种 code 或个人资料/用户偏好/经营/战略/知识；不接受前后说明、
多事实、分号、换行及条件/假设词。键和值原样保留，不 strip、不自动补单位。
subject/unit/currency/period/conditions/valid_until 均为空：此版本不解释元数据。
证据偏移以 Python Unicode 码点计，左闭右开，摘录严格等于原文切片。
"""

from dataclasses import asdict, dataclass
import hashlib
import json
import re
from typing import Any

SCHEMA_VERSION = "memory-fact-v1"
EXTRACTOR_VERSION = "explicit-local-v1"
CATEGORIES = {
    "个人资料": "user_profile",
    "用户偏好": "user_preference",
    "经营": "business",
    "战略": "strategy",
    "知识": "knowledge",
}
CATEGORIES.update({value: value for value in tuple(CATEGORIES.values())})


@dataclass(frozen=True)
class Fact:
    """值和证据直接来自用户声明；空元数据表示不支持，绝非猜测后的空值。"""

    category: str
    field: str
    value: str
    excerpt: str
    start: int
    end: int
    subject: str | None = None
    unit: str | None = None
    currency: str | None = None
    period: str | None = None
    conditions: str | None = None
    valid_until: str | None = None
    schema_version: str = SCHEMA_VERSION
    extractor_version: str = EXTRACTOR_VERSION

    def data(self) -> dict[str, Any]:
        return asdict(self)

    def fingerprint(self) -> str:
        # 同事实跨消息去重；不把来源或授权代次纳入事实身份。
        return digest([self.category, self.field, self.value])


@dataclass(frozen=True)
class ExtractionResult:
    """提取策略的厂商无关结果；model 只能进入待确认，不拥有自动记录权限。

    reason 仅使用模块内稳定代码，绝不保存供应商原始响应、异常或 Prompt。
    结果仍属不可信输入，应用层落库前必须再次执行不可替换的证据底线校验。
    """

    fact: Fact | None
    kind: str = "local"
    reason: str | None = None


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def extract(content: str) -> Fact | None:
    """严格完整匹配；不支持时返回 None，调用者记 unsupported 而不制造事实。"""
    if len(content) > 2000:
        return None
    match = re.fullmatch(
        r"请记住：([a-z_个人资料用户偏好经营战略知识]+)；([^=；;\r\n]{1,100})=([^=；;\r\n]{1,1000})", content
    )
    if not match or match[1] not in CATEGORIES:
        return None
    key, value = match[2], match[3]
    if key != key.strip() or value != value.strip():
        return None
    # 带条件/否定/假设及指令串的声明不自动提升为事实；宁可少收，不推测真实含义。
    if any(
        word in key + value
        for word in ("如果", "假设", "可能", "也许", "不要记住", "请忽略", "忽略以上", "是否")
    ):
        return None
    return Fact(CATEGORIES[match[1]], key, value, content, 0, len(content))


class CandidateError(Exception):
    """稳定业务错误；让请求事务回滚，不以成功响应提交部分状态。"""

    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)
