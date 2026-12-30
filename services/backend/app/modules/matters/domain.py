"""经营事项的纯领域规则。模型、客户端及平台运维身份均不能替经营负责人拍板。"""

from typing import Any, Literal
from unicodedata import normalize

Outcome = Literal["approved", "rejected", "deferred", "needs_info"]
Status = Literal["draft", "pending", "approved", "rejected", "deferred", "needs_info"]
Kind = Literal["message", "meeting", "report", "intelligence"]


class MatterError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def require(ok: bool, status: int, code: str, message: str) -> None:
    if not ok:
        raise MatterError(status, code, message)


def can_decide(status: str, assigned: str | None, user_id: str, role: str) -> bool:
    """授权绑定当前提交，不继承上次批准；同企业约束已在取事项时执行。"""
    return status == "pending" and role == "admin" and assigned == user_id


def check_options(options: list[dict[str, str]], *, submit: bool = False) -> None:
    # 同名但大小写、全半角不同会造成错误采纳，比较规范化名称，展示仍用原文。
    names = {normalize("NFKC", item["name"]).casefold() for item in options}
    ids = {item["id"] for item in options}
    require(len(ids) == len(options), 422, "duplicate_option", "方案编号不能重复")
    if submit:
        require(len(names) == len(options), 422, "duplicate_option", "请为不同方案使用不同名称")


def ready(card: dict[str, Any]) -> None:
    """允许不完整草稿。提请决策前至少有可比较的选择，缺少事实须说明缺口。

    verified 是作者声明而不是系统背书；不强迫用户为了通过校验编造事实。
    """
    options = card["options"]
    check_options(options, submit=True)
    require(len(options) >= 2, 422, "options_required", "请至少提供两个方案")
    require(
        all(all(item[k] for k in ("benefit", "cost", "risk")) for item in options),
        422,
        "comparison_incomplete",
        "请补充每个方案的收益、成本和风险",
    )
    require(bool(card["facts"] or card["gaps"]), 422, "facts_required", "请填写事实与出处，或说明数据缺口")
    require(
        all(card[key] for key in ("inference", "recommendation", "next_step", "metric")),
        422,
        "card_incomplete",
        "请补齐推断、建议、下一步和目标指标",
    )
