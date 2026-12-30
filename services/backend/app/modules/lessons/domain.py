"""共享版只有一个审核周期。驳回或撤销后重新提交必须重新取得授权。"""

from datetime import date, datetime, timedelta, timezone
from typing import Literal

Operation = Literal["approve", "reject", "revoke", "reuse"]
View = Literal["library", "mine", "audit"]
Status = Literal["pending", "published", "rejected", "revoked", "expired"]


class LessonError(Exception):
    """仅返回安全错误信息，不拼接部门、经验正文、凭证或复盘数据。"""

    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


def require(value: bool, status: int, code: str, message: str) -> None:
    if not value:
        raise LessonError(status, code, message)


def today() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


def transition(operation: Operation, status: str, *, owner: bool, admin: bool, in_scope: bool) -> str:
    """管理权限只用于审核和下架，不替代目标部门成员身份，也不能自行批准。"""
    if operation == "reuse":
        require(in_scope, 403, "outside_scope", "当前成员不在授权范围内")
        require(status == "published", 409, "not_published", "经验未发布、已撤销或已过期")
        return status
    if operation == "revoke":
        require(owner or admin, 403, "cannot_revoke", "仅提交人或企业管理员可撤销")
        require(status in ("pending", "published"), 409, "closed", "该经验已经结束")
        return "revoked"
    require(admin and not owner, 403, "independent_audit", "请由另一位企业管理员审核")
    require(status == "pending", 409, "not_pending", "仅可审核有效的待审经验")
    return "published" if operation == "approve" else "rejected"
