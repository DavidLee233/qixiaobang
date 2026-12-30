"""综合复盘的提交条件与指纹。各行动的指标、单位和周期可能不同，禁止累加。"""

from hashlib import sha256
import json
from typing import Any


class SummaryError(Exception):
    """仅传递稳定错误码和可操作提示，不把经营数据或请求键写入异常。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def require(ok: bool, status: int, code: str, message: str) -> None:
    if not ok:
        raise SummaryError(status, code, message)


def fingerprint(value: object) -> str:
    """规范化字典顺序；行动按稳定编号排序。摘要只比较输入变化，不作为授权。"""
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def counts(items: list[dict[str, Any]]) -> dict[str, int]:
    """待确认稿可供核对，但只有已确认或已放弃沉淀的最终结果计入复盘、达标数量。"""
    final = [
        item["review"]
        for item in items
        if item["status"] == "completed"
        and item["review"] is not None
        and item["review"]["status"] in ("confirmed", "dismissed")
    ]
    return {
        "total": len(items),
        "completed": sum(item["status"] == "completed" for item in items),
        "cancelled": sum(item["status"] == "cancelled" for item in items),
        "reviewed": len(final),
        "met_count": sum(review["met"] is True for review in final),
    }
