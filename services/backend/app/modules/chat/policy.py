"""问答执行策略：部署开关与整数用量上限，和诊断开关相互独立。

默认关闭；缺任一预算参数即不准入。这里不加载凭据、不访问数据库，也不按
截图的 token 换算定价。每日 token 上限是平台技术用量上限，不能冒充人民币
费用上限；帮豆单价由运营显式设置并随任务快照固定。
"""

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Policy:
    enabled: bool
    daily_tokens: int
    tokens_per_point: int
    max_output_tokens: int
    allowed_tenants: frozenset[str]
    max_input_bytes: int = 24000
    version: str = "chat-token-v1"


def load_policy() -> Policy:
    def number(name: str, maximum: int) -> int:
        try:
            value = int(os.environ.get(name, "0"))
        except ValueError:
            return 0
        return value if 0 < value <= maximum else 0

    daily = number("QXB_CHAT_DAILY_TOKEN_LIMIT", 10**12)
    points = number("QXB_CHAT_TOKENS_PER_POINT", 10**9)
    output = number("QXB_CHAT_MAX_OUTPUT_TOKENS", 4096)
    tenants = frozenset(
        x.strip() for x in os.environ.get("QXB_CHAT_ALLOWED_TENANTS", "").split(",") if x.strip()
    )
    return Policy(
        os.environ.get("QXB_CHAT_ENABLED", "0") == "1" and bool(daily and points and output and tenants),
        daily,
        points,
        output,
        tenants,
    )


def points_for(tokens: int, tokens_per_point: int) -> int:
    """整数向上取整，零用量保留零；参数来自已验证策略，不能接受客户端定价。"""
    return (tokens + tokens_per_point - 1) // tokens_per_point
