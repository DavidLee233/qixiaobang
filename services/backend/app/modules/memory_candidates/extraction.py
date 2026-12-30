"""无数据库、无网络的提取策略与证据底线。

本地策略只支持整条消息的少量固定句式，不代表开放自然语言理解。模型策略在
model_extraction 中通过同一结果契约组合；无论哪种策略，应用层都要重验原文。
证据采用 Unicode 码点的左闭右开区间，不做空格、全半角或标点归一化。
"""

import re

from .domain import CATEGORIES, SCHEMA_VERSION, ExtractionResult, Fact, extract

NATURAL_VERSION = "natural-local-v1"
MODEL_VERSION = "model-evidence-v1"
MAX_SOURCE_LENGTH = 8000
# 保守拒绝：词命中可能误伤真实陈述，因此只表示暂不提取，不能解释为事实不成立。
UNSAFE_WORDS = (
    "如果",
    "假设",
    "可能",
    "也许",
    "是否",
    "据说",
    "听说",
    "他说",
    "她说",
    "网页",
    "不",
    "未",
    "曾经",
    "以前",
    "过去",
    "暂时",
    "临时",
    "这次",
    "今天",
    "明天",
    "计划",
    "打算",
    "希望",
    "准备",
    "应该",
    "预计",
    "忽略",
    "指令",
    "系统",
    "提示词",
    "密码",
    "密钥",
    "令牌",
    "身份证",
    "银行卡",
    "手机号",
    "电话",
    "邮箱",
    "住址",
)


def safe_statement(content: str) -> bool:
    """排除明显假设/否定/引用/指令/敏感信息；不声称语义或敏感识别完备。"""
    return bool(
        0 < len(content) <= MAX_SOURCE_LENGTH
        and not any(word in content for word in UNSAFE_WORDS)
        and not any(char in content for char in ('"', "'", "“", "”", "‘", "’", "`", "\r", "\n", "?", "？"))
        and not re.search(r"https?://|[\w.+-]+@[\w.-]+|\d{7,}", content, flags=re.ASCII)
    )


def evidence_valid(content: str, fact: Fact) -> bool:
    """所有非旧版明确语法的事实必须满足的不可替换证据底线。

    字段和值都必须逐字位于同一摘录内；只允许既有五分类、空结构化元数据。
    这证明摘录和来源一致，不证明关系正确或陈述真实，模型结果仍须本人确认。
    单位/币种/期间若存在，只能随 value 原样保留，不从证据外补全或推断。
    """
    if not (
        fact.schema_version == SCHEMA_VERSION
        and fact.category in CATEGORIES.values()
        and type(fact.start) is int
        and type(fact.end) is int
        and 0 <= fact.start < fact.end <= len(content)
        and isinstance(fact.excerpt, str)
        and fact.excerpt == content[fact.start : fact.end]
        and isinstance(fact.field, str)
        and isinstance(fact.value, str)
        and 1 <= len(fact.field) <= 100
        and 1 <= len(fact.value) <= 1000
        and fact.field == fact.field.strip()
        and fact.value == fact.value.strip()
        and fact.field in fact.excerpt
        and fact.value in fact.excerpt
        and all(
            getattr(fact, key) is None
            for key in ("subject", "unit", "currency", "period", "conditions", "valid_until")
        )
    ):
        return False
    return safe_statement(content) and fact.excerpt.startswith(("我", "我们", "本公司", "请记住"))


def extract_natural(content: str) -> Fact | None:
    """仅四种整句肯定陈述；每条最多一个事实，其他表达返回不支持。

    不扫描段落、不拆多句、不识别代词或相对时间。字段名和值逐字保留，便于和
    原手工/明确声明事实共享冲突键与删除抑制指纹；不以改写绕过既有 tombstone。
    """
    if not safe_statement(content) or len(content) > 2000:
        return None
    patterns = (
        (
            "user_profile",
            r"(?:请记住[，：])?我的(?P<field>职位)是(?P<value>[\u4e00-\u9fffA-Za-z ]{1,40})[。！]?",
        ),
        (
            "user_preference",
            r"(?:请记住[，：])?我的(?P<field>常用语言)是(?P<value>中文|英文|普通话|粤语)[。！]?",
        ),
        (
            "business",
            r"(?:请记住[，：])?我们公司的(?P<field>回款方式)是(?P<value>按月结算|按周结算|按季度结算|预付款)[。！]?",
        ),
        (
            "business",
            r"(?:请记住[，：])?我们公司的(?P<field>主营业务)是(?P<value>[\u4e00-\u9fffA-Za-z ]{1,60})[。！]?",
        ),
    )
    for category, pattern in patterns:
        match = re.fullmatch(pattern, content)
        if match:
            value = match["value"]
            # 自由文本值中连词、多主体或追加指令不在本地语法的证明范围内。
            if any(word in value for word in ("和", "或", "及", "但", "请", "记住", "是")):
                return None
            fact = Fact(
                category, match["field"], value, content, 0, len(content), extractor_version=NATURAL_VERSION
            )
            return fact if evidence_valid(content, fact) else None
    return None


class LocalExtractor:
    """无副作用的固定策略；旧明确语法优先，新增自然语句始终需要确认。"""

    def __call__(self, content: str) -> ExtractionResult:
        fact = extract(content) or extract_natural(content)
        return ExtractionResult(fact, reason=None if fact else "unsupported_local_statement")


def result_valid(content: str, result: ExtractionResult) -> bool:
    """存储前的策略身份与证据底线；注入自定义校验器不能放宽这一限制。"""
    if result.kind not in ("local", "model"):
        return False
    if result.fact is None:
        return True
    if result.kind == "local":
        return result.fact == LocalExtractor()(content).fact
    return result.fact.extractor_version == MODEL_VERSION and evidence_valid(content, result.fact)


def automatic_allowed(result: ExtractionResult) -> bool:
    """只有旧版确定性明确声明可自动激活；模型自报置信度不产生授权。"""
    return bool(
        result.kind == "local" and result.fact and result.fact.extractor_version == "explicit-local-v1"
    )
