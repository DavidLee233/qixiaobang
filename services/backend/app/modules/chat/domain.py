"""纯领域规则，不依赖HTTP、数据库或供应商SDK。

任务状态与回答分开：问题保存不代表生成成功，调用结果未知不能自动重投。
首个切片仅建立持久意图与恢复能力，不启用尚未完成预算核算的真实调用。
"""

from dataclasses import dataclass


@dataclass
class ChatError(Exception):
    status: int
    code: str
    message: str


def require(condition: bool, status: int, code: str, message: str) -> None:
    if not condition:
        raise ChatError(status, code, message)


def cancellable(status: str) -> bool:
    """阻塞/排队可取消；已开始执行的取消需后续执行器确认，不能伪装中断上游。"""
    return status in {"blocked", "queued"}
