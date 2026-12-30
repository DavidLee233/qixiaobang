"""无框架业务规则：版本冲突、资料步骤及可公开内容的边界。"""

from datetime import UTC, datetime
from typing import Any

CATEGORIES = ("user_profile", "user_preference", "business", "strategy", "knowledge")
COMPANY_STEPS = {
    "1": ("full_name", "short_name", "position", "industry"),
    "2": ("products", "customer_value", "pricing", "delivery", "advantages"),
    "3": ("target_customers", "regions", "channels", "competitors", "challenges"),
    "4": ("brand", "founded_year", "website", "credentials", "cases"),
}


class WorkspaceError(Exception):
    """携带稳定状态/错误码；入口映射 HTTP，不把数据库细节交给客户端。"""

    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message
        super().__init__(message)


def require(condition: bool, status: int, code: str, message: str) -> None:
    if not condition:
        raise WorkspaceError(status, code, message)


def now() -> datetime:
    return datetime.now(UTC)


def instant(value: str) -> datetime:
    """拒绝无时区时间，避免服务端本地时区改变有效期语义。"""
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(result.tzinfo is not None, 422, "invalid_time", "时间必须包含时区")
        return result.astimezone(UTC)
    except (TypeError, ValueError) as exc:
        raise WorkspaceError(422, "invalid_time", "时间格式无效") from exc


def completeness(steps: dict[str, Any]) -> int:
    fields = [(step, key) for step, keys in COMPANY_STEPS.items() for key in keys if key != "position"]
    return sum(bool(steps.get(step, {}).get(key)) for step, key in fields) * 100 // len(fields)


def company_step(step: int, values: dict[str, Any]) -> dict[str, Any]:
    require(str(step) in COMPANY_STEPS, 422, "invalid_step", "资料步骤必须为1到4")
    require(set(values) <= set(COMPANY_STEPS[str(step)]), 422, "invalid_fields", "包含非本步骤字段")
    for key, value in values.items():
        require(
            isinstance(value, str) and len(value) <= 4000, 422, "invalid_field", "字段须为不超过4000字的文本"
        )
        if key == "website" and value:
            require(value.startswith(("https://", "http://")), 422, "invalid_url", "网站须为HTTP或HTTPS地址")
        if key == "founded_year" and value:
            require(value.isdigit() and 1800 <= int(value) <= now().year, 422, "invalid_year", "成立年份无效")
    return {key: value.strip() for key, value in values.items()}
