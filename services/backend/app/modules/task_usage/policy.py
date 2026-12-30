"""任务出站策略独立于问答/诊断，默认关闭；整数技术限额不是人民币报价。

token、audio_ms和request不可混加。每个单位分别有平台UTC日上限，报告/纪要/情报
及语义嵌入共用token池，ASR用音频毫秒池，按次重排用request池；均还受同一用户真实帮豆账本限制。费率在首次任务阶段
冻结，重试和跨日续跑不采用新价格；策略变化不授权换接收方。
"""

from dataclasses import dataclass
import os

MANAGED_PROVIDER = "task-managed-v1"


@dataclass(frozen=True)
class Policy:
    enabled: bool
    allowed_tenants: frozenset[str]
    daily_tokens: int
    daily_audio_ms: int
    tokens_per_point: int
    audio_ms_per_point: int
    max_output_tokens: int
    max_input_bytes: int
    version: str = "task-usage-v1"
    # 尾部默认值保持旧位置构造兼容；请求数池未明确配置时不能按 token 池放行。
    daily_requests: int = 0
    requests_per_point: int = 0


def load_policy() -> Policy:
    def number(name: str, maximum: int, default: str = "0") -> int:
        try:
            value = int(os.environ.get(name, default))
        except ValueError:
            return 0
        return value if 0 < value <= maximum else 0

    tenants = frozenset(
        x.strip() for x in os.environ.get("QXB_TASK_ALLOWED_TENANTS", "").split(",") if x.strip()
    )
    daily = number("QXB_TASK_DAILY_TOKEN_LIMIT", 10**12)
    price = number("QXB_TASK_TOKENS_PER_POINT", 10**9)
    output = number("QXB_TASK_MAX_OUTPUT_TOKENS", 4096)
    bound = number("QXB_TASK_MAX_INPUT_BYTES", 128000, "128000")
    return Policy(
        os.environ.get("QXB_TASK_ENABLED", "0") == "1"
        and bool(tenants and daily and price and output and bound),
        tenants,
        daily,
        number("QXB_TASK_DAILY_AUDIO_MS_LIMIT", 10**12),
        price,
        number("QXB_TASK_AUDIO_MS_PER_POINT", 10**9),
        output,
        bound,
        daily_requests=number("QXB_TASK_DAILY_REQUEST_LIMIT", 10**12),
        requests_per_point=number("QXB_TASK_REQUESTS_PER_POINT", 10**9),
    )


def points_for(amount: int, units_per_point: int) -> int:
    """只以可靠整数用量向上取整，不把未知None或布尔值当零。"""
    return (amount + units_per_point - 1) // units_per_point
