"""企业指标的纯规则：评价同一期实绩、辅助本人研判、准备待人工核对的决策卡。

调用方负责输入格式、在职管理员身份、租户隔离和指标版本，并在分析与建卡时分别
重验本人情报任务的可读性和版本。本模块不访问数据库、不调模型、不记录输入；
返回新字典，不修改历史快照。事项去重、保存和审批由持有事务的调用方负责。
"""

from decimal import Decimal, localcontext
from typing import Any
from .comparison import comparison_note


_DIRECTION = {"at_least": "不低于", "at_most": "不高于"}
_RISK = {"pending": "待补实绩", "healthy": "达标", "warning": "预警", "critical": "严重偏离"}
_ADVICE = {
    "pending": "补录同一期间、同一单位的实绩，核对出处后再判断是否达标。",
    "healthy": "保持现行安排，下一期按同一口径复查，关注是否持续达标。",
    "warning": "按业务环节拆分差额，安排复查；若不利差额达到阈值，提请专项决策。",
    "critical": "优先核对原始台账和统计口径，确认偏差后提请负责人审议纠偏方案。",
}
_IMPACT = {
    "threat": ("威胁", "核对可能受影响的业务范围，估算最坏情形下的损失和应对成本。"),
    "opportunity": ("机会", "核对适用的客户或渠道，比较小范围试点的预期收益与投入。"),
    "uncertain": ("影响不确定", "分别列出支持和反对这一判断的证据，补齐可比较的数据后再评估。"),
}


def evaluate(row: dict[str, Any]) -> dict[str, Any]:
    """按指标本身的计量单位比较，不计算比例，也不把缺测当作零。

    差额始终是实绩减目标，只有评定风险时才按目标方向换算不利幅度。
    两端最多 12 位整数、4 位小数，异号相减还可能多出一位整数。局部精度
    留足进位空间，避免受调用方的舍入精度影响；输出不用指数、负零或浮点数。
    """
    if row["actual"] is None:
        return {"risk": "pending", "gap": None, "recommendation": _ADVICE["pending"]}

    with localcontext() as ctx:
        ctx.prec = 24
        gap = Decimal(row["actual"]) - Decimal(row["target"])
        adverse = {"at_least": -gap, "at_most": gap}[row["direction"]]
        # 必须先判达标。阈值为零时，恰好达标仍然健康，只有不利偏差才触发严重风险。
        if adverse <= 0:
            risk = "healthy"
        elif adverse >= Decimal(row["threshold"]):
            risk = "critical"
        else:
            risk = "warning"
        value = format(gap.normalize(), "f") if gap else "0"
    return {"risk": risk, "gap": value, "recommendation": _ADVICE[risk]}


def _signal(result: dict[str, Any]) -> str:
    """只解释已交付的结构化判断，不将模型摘要、来源或背景资料当作可验证事实。

    情报模块在来源校验和持久去重后才写入 accepted。跨期基线的首次建档、
    重复证据和冲突观察都不算变化；旧任务即便有条目，也没有同等的校验证据。
    缺失或矛盾的统计保守降级，不凭条目标题、候选数量或未知规则推断变化。
    """
    items = result.get("items")
    judgment = result.get("judgment")
    if not isinstance(judgment, dict):
        judgment = {}
    suppressed = judgment.get("suppressed")
    conflict = suppressed.get("conflicting_observation") if isinstance(suppressed, dict) else None
    caution = "另有冲突观察被排除，请先核对来源口径。" if type(conflict) is int and conflict > 0 else ""
    if result.get("no_update") is True and not items:
        return "本次没有可交付的新变化，不能据此认定外部情况未变。" + caution
    accepted = judgment.get("accepted")
    if (
        result.get("no_update") is False
        and isinstance(items, list)
        and items
        and type(accepted) is int
        and accepted == len(items)
    ):
        rule = judgment.get("rule_version")
        if rule == "baseline-v1":
            return f"本次有{accepted}条可核对前后值的跨期数值变化。" + caution
        if rule == "evidence-v1":
            return f"本次有{accepted}条通过来源引文校验的事件或变化。" + caution
    return "现有信息不足以确认可验证变化，请回看原情报并核对来源。" + caution


def _target(row: dict[str, Any]) -> str:
    return f"{row['name']}{_DIRECTION[row['direction']]}{row['target']}{row['unit']}"


def _observation(row: dict[str, Any]) -> str:
    if row["actual"] is None:
        return "尚未填报实绩，无法计算差额"
    return f"实绩为{row['actual']}{row['unit']}，实绩减目标为{row['gap']}{_delta_unit(row)}"


def _delta_unit(row: dict[str, Any]) -> str:
    """比例按绝对差值比较；例如从 20% 到 21% 相差 1 个百分点，而非增长 1%。"""
    return "个百分点" if row["unit"] in {"%", "％"} else str(row["unit"])


def analyze(row: dict[str, Any], context: dict[str, Any], result: dict[str, Any]) -> dict[str, str]:
    """仅向本人展示人工假设及理由。外部信号不参与风险评级，不能替代企业实绩。"""
    impact, follow_up = _IMPACT[context["impact"]]
    return {
        "analysis": (
            f"{row['period_start']} 至 {row['period_end']}，目标为{_target(row)}。"
            f"{_observation(row)}，当前判断：{_RISK[row['risk']]}。{_signal(result)}"
            f"{comparison_note(row, result)}"
            f"人工研判：{impact}。填写的理由：『{context['reason']}』。"
            "这项判断仍需核实，现有材料不能证明情报与指标之间存在因果关系。"
        ),
        "recommendation": f"{row['recommendation']}{follow_up}",
    }


def draft(
    row: dict[str, Any], context: dict[str, Any] | None, analysis: dict[str, str] | None
) -> dict[str, Any]:
    """生成可编辑的完整 Card，不作采纳、提交或派工决定。

    卡片正文可能分享给审批人，不能把仅供本人查看的分析文本当作脱敏模板。
    有情报时只保留版本引用，按固定枚举给出核对方向。即使分析含原文、个人
    理由或内部定位，也不拼入任何共享字段。引用不授予读取原件的权限。
    """
    period = f"{row['period_start']} 至 {row['period_end']}"
    target = _target(row)
    risk = row["risk"]
    pending = risk == "pending"
    sources = []
    check = ""
    if context is not None:
        sources.append(
            {
                "kind": "intelligence",
                "id": context["intelligence_id"],
                "version": context["intelligence_version"],
            }
        )
        # 只使用规则内固定的建议，不复制 analysis 的任一字段。缺少研判时不推断影响方向。
        check = "请本人核对情报与指标的期间和适用范围，关联不代表因果。"
        if analysis is not None:
            check += _IMPACT[context["impact"]][1]

    # 尚无实绩时比较两种补数方式，避免仅凭目标或外部事件就建议调整经营。
    # 已有实绩时给出维持与试点两种选择，试点是否可执行仍取决于人工审批。
    if pending:
        options = [
            {
                "id": "collect",
                "name": "先汇齐完整台账",
                "benefit": "覆盖本期全部记录，便于与目标直接比较",
                "risk": "缺失记录可能推迟判断",
                "cost": "需要逐项催收、核对和汇总",
            },
            {
                "id": "sample",
                "name": "先抽样核对再补齐",
                "benefit": "及早发现漏记和口径差异",
                "risk": "样本可能偏离整体，不能替代完整实绩",
                "cost": "需要设计样本并在补齐后复核",
            },
        ]
    else:
        options = [
            {
                "id": "monitor",
                "name": "维持现行安排并复查",
                "benefit": "保留可比记录，减少调整对业务的干扰",
                "risk": "若偏差持续，可能错过调整时机",
                "cost": "需要跟踪数据并复核台账",
            },
            {
                "id": "pilot",
                "name": "小范围试点后再决定是否推广",
                "benefit": "通过对照评估调整对指标的影响",
                "risk": "试点结果未必适用于其他业务范围",
                "cost": "需要安排试点人员、对照样本和复盘时间",
            },
        ]

    return {
        "title": f"{row['name']}：{_RISK[risk]}，提请研判",
        "question": f"{period}，应如何补齐并核实{row['name']}的实绩？"
        if pending
        else f"{period}，针对{row['name']}应维持现行安排还是开展试点？",
        "goal": f"核实{period}的实绩，对照目标：{target}。",
        "facts": [
            {
                "statement": (
                    f"指标第{row['version']}版（{period}）：{target}，"
                    f"不利差额阈值为{row['threshold']}{_delta_unit(row)}。{_observation(row)}。"
                ),
                "source": row["source"],
                # 录入和计算并不表示已由人核实原始台账。
                "verified": False,
            }
        ],
        "assumptions": "目标和实绩采用相同的统计范围、期间和单位，尚需核实。",
        "gaps": ("缺少本期实绩和完整台账。" if pending else "尚需核实台账完整性和各业务环节的贡献。") + check,
        "inference": f"依照本期目标方向和阈值，当前判断为{_RISK[risk]}。仅凭本期数据无法确定原因。",
        "options": options,
        "recommendation": _ADVICE[risk],
        "dissent": "抽样结果不能代表完整期间。"
        if pending
        else "单期结果可能受短期波动影响，调整前应核对可比样本。",
        "next_step": "请发起人核对事实和方案，明确负责人、成本与复查日期后再提交人工审批。",
        "metric": f"{period}，{target}；同口径复查实绩与目标的差额。",
        "sources": sources,
    }
