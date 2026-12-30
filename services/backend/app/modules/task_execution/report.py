"""分章报告的纯规则：固定计划、有限检查点及可交付正文边界。

只处理服务端签发的工作项，不读数据库、不联网、不计算余额。来源全文不复制到
检查点；成功章节作为私有派生内容持久保存，完成前不进入公开成果。计划从本人
明确输入冻结，不能通过重试改变顺序、接收方或绕开未知费用核对。
"""

from copy import deepcopy
import json
from typing import Any

from .domain import digest, require

SCHEMA = "report-sections.v1"
MAX_SECTIONS = 16
MAX_BODY_BYTES = 196608


def checked_plan(value: tuple[str, ...]) -> tuple[str, ...]:
    """空计划保留旧单次生成；分章须2..16个唯一、无控制字符的章节名。"""
    require(isinstance(value, tuple), "invalid_report_plan", 422)
    require(not value or 2 <= len(value) <= MAX_SECTIONS, "invalid_report_plan", 422)
    require(
        all(
            isinstance(item, str)
            and 0 < len(item) <= 200
            and item == item.strip()
            and not any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in item)
            for item in value
        ),
        "invalid_report_plan",
        422,
    )
    require(len(set(value)) == len(value), "invalid_report_plan", 422)
    return value


def initial(plan: tuple[str, ...]) -> dict[str, Any]:
    """由准入层构造，HTTP不接受客户端自带检查点或已完成正文。"""
    checked_plan(plan)
    require(bool(plan), "invalid_report_plan", 422)
    return {
        "schema": SCHEMA,
        "plan": list(plan),
        "sections": [],
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }


def state(checkpoint: dict[str, Any]) -> tuple[tuple[str, ...], int]:
    """每次恢复重新验证游标与结构；损坏检查点不可当空计划从第一章重跑。"""
    require(
        isinstance(checkpoint, dict)
        and set(checkpoint) == {"schema", "plan", "sections", "usage"}
        and checkpoint["schema"] == SCHEMA
        and isinstance(checkpoint["plan"], list)
        and isinstance(checkpoint["sections"], list),
        "invalid_checkpoint",
    )
    plan = checked_plan(tuple(checkpoint["plan"]))
    count = len(checkpoint["sections"])
    require(bool(plan) and count < len(plan), "invalid_checkpoint")
    for index, item in enumerate(checkpoint["sections"]):
        require(
            isinstance(item, dict)
            and set(item) == {"heading", "body", "source_ids"}
            and item["heading"] == plan[index]
            and isinstance(item["body"], str)
            and 0 < len(item["body"].strip()) <= 8192
            and "\x00" not in item["body"]
            and isinstance(item["source_ids"], list)
            and 0 < len(item["source_ids"]) <= 64
            and all(isinstance(ref, str) for ref in item["source_ids"])
            and len(set(item["source_ids"])) == len(item["source_ids"]),
            "invalid_checkpoint",
        )
    usage = checkpoint["usage"]
    require(
        isinstance(usage, dict)
        and set(usage) == {"input_tokens", "output_tokens"}
        and all(v is None or (type(v) is int and 0 <= v <= 16 * 10**12) for v in usage.values()),
        "invalid_checkpoint",
    )
    require(
        len(json.dumps(checkpoint["sections"], ensure_ascii=False).encode("utf-8")) <= MAX_BODY_BYTES,
        "invalid_checkpoint",
    )
    return plan, count


def binding(checkpoint: dict[str, Any]) -> dict[str, Any]:
    """仅计划摘要和当前章号写入费用快照，正文不写账本。"""
    plan, index = state(checkpoint)
    return {"report_plan_digest": digest(plan), "report_section_index": index}


def append(checkpoint: dict[str, Any], payload: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
    """成功回执只追加当前一章；调用者仍须同事务结算、保存并发布进度。

    模型结构/引用在适配层校验，本层重复守住计划顺序和合并大小；最终章达到
    容量上限时明确失败，不截断已付费内容后伪装整份报告完成。
    """
    plan, index = state(checkpoint)
    require(
        set(payload) == {"sections"}
        and isinstance(payload["sections"], list)
        and len(payload["sections"]) == 1
        and isinstance(payload["sections"][0], dict)
        and payload["sections"][0].get("heading") == plan[index],
        "invalid_provider_result",
        422,
    )
    result = deepcopy(checkpoint)
    result["sections"].append(deepcopy(payload["sections"][0]))
    require(
        len(json.dumps(result["sections"], ensure_ascii=False).encode("utf-8")) <= MAX_BODY_BYTES,
        "report_too_large",
        422,
    )
    require(set(usage) == {"input_tokens", "output_tokens"}, "invalid_provider_result", 422)
    for field in usage:
        before, current = result["usage"][field], usage[field]
        require(
            current is None or (type(current) is int and 0 <= current <= 10**12),
            "invalid_provider_result",
            422,
        )
        result["usage"][field] = None if before is None or current is None else before + current
    return result
