"""授权后的可比性门槛。仅供本人预览；不推断行业排名、不跨单位换算、不回填企业实绩。"""

from calendar import monthrange
from datetime import date
from decimal import Decimal, localcontext
import re
from typing import Any


def _periods(row: dict[str, Any]) -> set[str]:
    """接受明确日期范围及完整自然月、季、年。拒绝把月中试点和整月情报直接相比。"""
    start = date.fromisoformat(row["period_start"])
    end = date.fromisoformat(row["period_end"])
    periods = {f"{start}至{end}", f"{start}/{end}"}
    if start == end:
        periods.add(str(start))
    if start.day != 1 or start.year != end.year or end.day != monthrange(end.year, end.month)[1]:
        return periods
    year = start.year
    if start.month == end.month:
        periods.update(
            {f"{year}-{start.month:02d}", f"{year}年{start.month}月", f"{year}年{start.month:02d}月"}
        )
    if end.month % 3 == 0 and start.month == end.month - 2:
        periods.update({f"{year}Q{end.month // 3}", f"{year}年第{end.month // 3}季度"})
    if start.month == 1 and end.month == 12:
        periods.add(f"{year}年")
    return periods


def comparison_note(row: dict[str, Any], result: dict[str, Any]) -> str:
    """结构化基线仅说明外部观测发生变化，不代表外部主体就是本企业。
    多个匹配对象无法确定对标主体时拒绝挑选有利数字；冲突、旧协议或缺测也不算差值。
    """
    items, rule = result.get("items"), result.get("judgment")
    if not (
        result.get("no_update") is False
        and isinstance(items, list)
        and items
        and isinstance(rule, dict)
        and rule.get("rule_version") == "baseline-v1"
        and type(rule.get("accepted")) is int
        and rule["accepted"] == len(items)
    ):
        return ""
    counts = rule.get("suppressed")
    if isinstance(counts, dict) and counts.get("conflicting_observation"):
        return "存在冲突，不作数值对标。"
    periods = _periods(row)
    matches = []
    for item in items:
        if not isinstance(item, dict) or item.get("change_type") != "fact_change":
            continue
        metadata = item.get("comparison")
        if not isinstance(metadata, dict):
            continue
        period = metadata.get("period")
        if (
            metadata.get("metric") == row["name"]
            and metadata.get("unit") == row["unit"]
            and isinstance(period, str)
            and period.strip() in periods
        ):
            matches.append(item)
    if not matches:
        return "未找到名称、单位和期间同时匹配的外部指标，不作数值对标。"
    if len(matches) > 1:
        return "多个外部观察符合口径，请先核对主体，不自动选取或平均。"
    values = [matches[0].get(k) for k in ("before", "after")]
    if not all(isinstance(v, str) and re.fullmatch(r"-?[0-9]{1,12}(\.[0-9]{1,4})?", v) for v in values):
        return "外部数值超出本中心口径，不作数值对标。"
    before, after = (Decimal(str(v)) for v in values)
    if before == after:
        return ""
    unit = row["unit"]
    text = f"同名同期外部观察由{before:f}{unit}变为{after:f}{unit}。"
    if row["actual"] is not None:
        with localcontext() as ctx:
            ctx.prec = 24
            delta = Decimal(row["actual"]) - after
            label = "个百分点" if unit in {"%", "％"} else unit
            text += f"企业实绩减外部最新值为{delta.normalize() if delta else 0:f}{label}。"
    return text + "请回看情报确认对标主体和统计范围，外部值不参与健康评级。"
