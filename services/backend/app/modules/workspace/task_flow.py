"""宿主任務接线：真实来源、持久执行意图与旧 Task 投影共享请求事务。

HTTP 不能指定客户端、厂商或费用策略。生产选择器只在独立受管开关有效时选择
预算组合根，默认关闭；测试在组合边界注入合成客户端，随后驱动真实 worker。读取结果必须
走执行门面的来源复核，禁止旧详情或列表从 Task 缓存绕过权限检查。
"""

from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.task_execution.public import SourceRef, TaskExecution
from app.modules.task_execution.domain import ExecutionError
from .application import Workspace
from .domain import WorkspaceError, require
from .task_execution_access import TaskExecutionAccess


def selected_provider(kind: str) -> str | None:
    """独立部署开关选择受管执行器；实际企业准入、配置和预算仍由领取时核对。

    问答或诊断开关不授权业务任务；情报复用相同预算、核对和冻结路由守卫。
    """
    from app.modules.task_usage.policy import MANAGED_PROVIDER, load_policy

    return (
        MANAGED_PROVIDER
        if kind in {"report", "meeting", "voice", "intelligence"} and load_policy().enabled
        else None
    )


class TaskFlow:
    def __init__(self, session: Session, actor: Principal, workspace: Workspace):
        self.workspace = workspace
        self._session, self._actor = session, actor
        self._alerts: dict[str, str] | None = None
        self.access = TaskExecutionAccess(session, actor)
        self.execution = TaskExecution(session, actor, self.access)

    def create(
        self,
        kind: str,
        title: str,
        key: str,
        refs: tuple[SourceRef, ...],
        *,
        report_sections: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """来源必须先可用，再创建宿主任務；失败由请求依赖整体回滚。

        无提供方仍保存已确认的引用及授权代次，不凭标题编造成果。重试绑定原来源，
        相同幂等键变更选材会明确冲突，不产生第二个任务。
        """
        self.access.capture(kind, refs)
        row = self.workspace.create_task(kind, title, key)
        self.execution.enqueue(
            task_id=row["id"],
            kind=kind,
            title=title,
            request_key=key,
            sources=refs,
            provider_key=selected_provider(kind),
            report_sections=report_sections,
        )
        return self.visible(self.workspace.store.get("Task", row["id"]))

    def visible(self, row: dict[str, Any]) -> dict[str, Any]:
        require(row["status"] != "deleted", 404, "not_found", "任务不存在或已删除")
        if "execution_version" not in row["data"]:
            return {
                **row,
                "data": {
                    **row["data"],
                    "title": row["data"].get("display_title", row["data"]["title"]),
                    **({"audio_segment_count": 0} if row["kind"] == "meeting" else {}),
                },
            }
        view = self.execution.get(row["id"])
        values = {key: value for key, value in view.items() if key not in {"id", "kind", "status"}}
        previous = dict(row["data"])
        if row["kind"] == "report":
            previous.pop("report_progress", None)
        return {
            **row,
            "status": view["status"],
            "data": {**previous, **values, "title": row["data"].get("display_title", values["title"])},
        }

    def notification(self, row: dict[str, Any]) -> dict[str, Any]:
        """情报提醒仅作本人任务索引，读取时重新验证来源和授权代次。

        不复制成果、来源或主题正文到通知。失效返回固定提示，连任务编号都不
        提供；旧客户端即使缓存任务链接，任务详情仍会独立重验。此读取不调用
        外部服务、不改变read_at；SQL/存储故障继续抛出，不能伪装成权限失效。
        """
        data = row["data"]
        if data.get("kind") == "metric_risk":
            # 每个请求只查一次当前风险，降权、修正或跨期时旧通知立即失效。
            from app.modules.metrics.public import alert_keys

            if self._alerts is None:
                self._alerts = alert_keys(self._session, self._actor)
            if row["id"] not in self._alerts or row["status"] != "active":
                return {
                    **row,
                    "status": "cancelled",
                    "data": {"available": False, "title": "指标提醒已失效", "read_at": data.get("read_at")},
                }
        if data.get("kind") != "intelligence":
            # 旧工作区通知没有派生成果依赖，保留原有正文/已读操作并补统一
            # 可用性字段；不能因新增情报校验让已有通知全部变为不可操作。
            return {**row, "data": {**data, "available": row["status"] not in {"cancelled", "deleted"}}}
        available = False
        if row["status"] == "active" and isinstance(data.get("task_id"), str):
            try:
                task = self.visible(self.workspace.store.get("Task", data["task_id"]))
                result = task["data"].get("result")
                available = bool(
                    task["kind"] == "intelligence"
                    and task["status"] == "succeeded"
                    and isinstance(result, dict)
                    and result.get("items")
                    and result.get("no_update") is False
                )
            except (ExecutionError, WorkspaceError) as exc:
                if exc.code != "not_found":
                    raise
        if available:
            return {**row, "data": {**data, "available": True}}
        return {
            **row,
            "status": "cancelled",
            "data": {"title": "情报提醒已失效", "read_at": data.get("read_at"), "available": False},
        }

    def retry(self, task_id: str, version: int) -> dict[str, Any]:
        self.workspace.writable()
        row = self.workspace.store.get("Task", task_id)
        require(row["version"] == version, 409, "version_conflict", "任务已变更，请刷新")
        if "execution_version" not in row["data"]:
            return self.workspace.retry_task(task_id, version)
        self.execution.retry(
            task_id, row["data"]["execution_version"], provider_key=selected_provider(row["kind"])
        )
        return self.visible(self.workspace.store.get("Task", task_id))

    def cancel(self, task_id: str, version: int) -> dict[str, Any]:
        self.workspace.writable()
        row = self.workspace.store.get("Task", task_id)
        require(row["version"] == version, 409, "version_conflict", "任务已变更，请刷新")
        if "execution_version" not in row["data"]:
            require(
                row["status"] in {"blocked", "queued", "running"}, 409, "invalid_transition", "任务无法取消"
            )
            return self.workspace.store.change("Task", task_id, version, row["data"], "cancelled")
        self.execution.cancel(task_id, row["data"]["execution_version"])
        return self.visible(self.workspace.store.get("Task", task_id))
