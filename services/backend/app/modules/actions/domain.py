"""阶段三经营行动的角色、状态和事件规则。只计算下一步，不读取事项或原始资料。

派发时的事项版本、账号资格和请求去重由应用层核对。后续事件只认本行动的
当前状态和操作者职责，原卡修订不会改变已经派发的行动，也不会授权查看原卡。
"""

from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

ActionStatus = Literal["todo", "in_progress", "blocked", "pending_review", "completed", "cancelled"]
# create 只在派发成功时由服务端写入首条历史，不允许作为事件重置现有行动。
Operation = Literal[
    "start", "progress", "block", "resume", "submit", "accept", "return", "extend", "cancel", "reassign"
]
Deadline = Literal["upcoming", "today", "overdue", "attention"]


class ActionError(Exception):
    """提供给接口层的稳定业务错误。提示不拼接用户说明、完成凭证或内部账号信息。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def require(ok: bool, status: int, code: str, message: str) -> None:
    """拒绝时立即中止，由调用方统一回滚此次写入。"""
    if not ok:
        raise ActionError(status, code, message)


def today() -> date:
    """按北京当前使用的 UTC+8 划分自然日，不依赖宿主本地时区或时区数据库。"""
    return datetime.now(timezone(timedelta(hours=8))).date()


# 每个操作只列出允许的原状态和目标状态。终态没有出口，未知状态也不能被
# 延期或取消。派发人与负责人可以是同一人，按本次操作选择需要核对的职责。
_OPEN = ("todo", "in_progress", "blocked", "pending_review")
_ASSIGNEE = {
    "start": {"todo": "in_progress"},
    "progress": {"in_progress": "in_progress"},
    "block": {"todo": "blocked", "in_progress": "blocked"},
    "resume": {"blocked": "in_progress"},
    "submit": {"in_progress": "pending_review"},
}
_DISPATCHER = {
    # 待验收的旧提交不代表新负责人的交付；转派后必须由接手人重新提交。
    "reassign": {state: "in_progress" if state == "pending_review" else state for state in _OPEN},
    "accept": {"pending_review": "completed"},
    "return": {"pending_review": "in_progress"},
    "extend": {state: state for state in _OPEN},
    "cancel": {state: "cancelled" for state in _OPEN},
}


def _valid_text(value: object) -> bool:
    """说明和凭证都必须有实际文字，保留原值供应用层写入历史。"""
    return isinstance(value, str) and len(value) <= 2000 and bool(value.strip())


def transition(
    status: str,
    progress: int,
    due_date: date,
    is_dispatcher: bool,
    is_assignee: bool,
    event: dict[str, Any],
) -> tuple[str, int, date]:
    """校验一个事件，返回新状态、进度和截止日期，不修改传入的事件或持久状态。

    调用方在同一事务内核对版本、取得当前快照和服务端权限标志，成功后再将
    新快照和历史原子写入。重放先由调用方按请求键处理，不能用重复执行状态
    转换代替幂等检查。先验职责再验状态，避免无权操作的人探知当前是否可处理。
    """
    operation = event.get("operation")
    if not isinstance(operation, str) or (operation not in _ASSIGNEE and operation not in _DISPATCHER):
        raise ActionError(422, "invalid_operation", "请选择有效的行动操作")
    if operation in _ASSIGNEE:
        require(is_assignee, 403, "assignee_required", "仅行动负责人可以执行此操作")
        targets = _ASSIGNEE[operation]
    else:
        require(is_dispatcher, 403, "dispatcher_required", "仅行动派发人可以执行此操作")
        targets = _DISPATCHER[operation]
    require(status in targets, 409, "invalid_transition", "当前行动状态不允许此操作，请刷新后重试")
    require(_valid_text(event.get("note")), 422, "invalid_note", "请填写 1 至 2000 字的操作说明")

    # DTO 展开后可能包含值为 None 的可选字段。只有 None 等同未传，不能忽略
    # 客户端遗留的 0、空串或 false，否则历史可能记录本次操作并未使用的数据。
    for field, allowed in (
        ("progress", "progress"),
        ("evidence", "submit"),
        ("due_date", "extend"),
        ("attachment_id", "submit"),
        ("assignee_id", "reassign"),
    ):
        require(
            operation == allowed or event.get(field) is None,
            422,
            "unexpected_field",
            "请移除与本次操作无关的字段",
        )
    confirmed = event.get("confirmed")
    if operation == "submit" or operation in _DISPATCHER:
        require(confirmed is True, 422, "confirmation_required", "请明确确认本次操作")
    else:
        require(confirmed is None, 422, "unexpected_field", "本次操作不需要确认字段")

    if operation == "reassign":
        require(_valid_text(event.get("assignee_id")), 422, "invalid_assignee", "请选择接手人")
    elif operation == "progress":
        # 允许进度持平并补充说明。布尔值在 Python 中是整数子类，不能当作 1%。
        value = event.get("progress")
        if type(value) is not int or not 1 <= value <= 99 or value < progress:
            raise ActionError(422, "invalid_progress", "进度须为 1 至 99 的整数且不能回退")
        progress = value
    elif operation == "submit":
        require(_valid_text(event.get("evidence")), 422, "invalid_evidence", "请填写 1 至 2000 字的完成凭证")
    elif operation == "accept":
        # 提交凭证只进入待验收，退回、阻塞、取消也保留原进度。只有验收通过才记满。
        progress = 100
    elif operation == "extend":
        # 逾期行动可以延至北京今天，未逾期行动仍须严格晚于原截止日。
        # 排除 datetime 子类，避免日期与时间戳混合比较产生异常或跨日误判。
        proposed = event.get("due_date")
        if type(proposed) is not date or proposed <= due_date or proposed < today():
            raise ActionError(422, "invalid_due_date", "新的截止日期须晚于原截止日期且不早于北京时间今天")
        due_date = proposed

    return targets[status], progress, due_date
