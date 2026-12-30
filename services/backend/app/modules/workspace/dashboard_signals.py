"""驾驶舱情报桥。仅返回本人可读且有新增事件的任务定位，不装配搜索或执行器。"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.task_execution.public import ExecutionError, TaskExecution
from .models import Task
from .task_execution_access import TaskExecutionAccess

WINDOW = 20


def recent_changes(session: Session, actor: Principal, page: int, size: int) -> dict[str, Any]:
    """在有限窗口内先重验授权再计数分页，不泄露失效标题、条数或原始资料。

    没有执行代次的旧占位任务不能凭工作区缓存晋升为情报。执行门面复核同意、
    主题及所有引用（含基线前值），不触发扫描或扣费。最终按宿主版本再读标题，
    防止等待授权锁前刚删除、改名或换版的旧任务进入响应。
    """
    task_scope = (
        Task.tenant_id == actor.tenant_id,
        Task.owner_id == actor.user_id,
        Task.kind == "intelligence",
        Task.status == "succeeded",
    )
    candidates = session.execute(
        select(
            Task.id,
            Task.version,
            Task.data["execution_version"],
            Task.data[("result", "no_update")].as_boolean(),
        )
        .where(*task_scope)
        .order_by(Task.updated_at.desc(), Task.id)
        .limit(WINDOW)
    ).all()
    execution = TaskExecution(session, actor, TaskExecutionAccess(session, actor))
    available: dict[str, int] = {}
    for identifier, version, expected, unchanged in candidates:
        # 执行器在同一事务写回 no_update。仅用明确的无变化标记排除候选，
        # 不能提前加到 WHERE：无变化任务也占最近 20 个名额。缺字段或有变化
        # 一律交回公开门面验源，不能靠宿主投影授予访问或恢复已清理的结果。
        if unchanged is True or type(expected) is not int or expected < 1:
            continue
        try:
            view = execution.get(identifier)
        except ExecutionError as exc:
            # 清理后的孤立引用不可见，其他执行异常不得静默伪装成没有情报。
            if exc.code == "not_found":
                continue
            raise
        result = view.get("result")
        if (
            view.get("kind") == "intelligence"
            and view.get("status") == "succeeded"
            and view.get("execution_version") == expected
            and isinstance(result, dict)
            and result.get("no_update") is False
            and isinstance(result.get("items"), list)
            and result["items"]
        ):
            available[identifier] = version
    items: list[dict[str, Any]] = []
    if available:
        titles = session.execute(
            select(
                Task.id,
                Task.version,
                Task.updated_at,
                Task.data["display_title"].as_string(),
                Task.data["title"].as_string(),
            )
            .where(*task_scope, Task.id.in_(available))
            .order_by(Task.updated_at.desc(), Task.id)
        )
        for identifier, version, stamp, display, title in titles:
            if available[identifier] == version:
                items.append(
                    {
                        "id": identifier,
                        "version": version,
                        "title": display or title,
                        "status": "succeeded",
                        "updated_at": stamp,
                    }
                )
    return {
        "items": items[(page - 1) * size : page * size],
        "page": page,
        "page_size": size,
        "total": len(items),
    }
