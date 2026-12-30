"""会议资料管理用例：展示别名、受权导出和事务化删除。

只通过宿主与商务公开门面管理资料，不调用模型或读写音频磁盘。展示名称与
不可变执行意图标题分开，避免更名破坏历史幂等键、发送许可和费用证据。
删除保留最小任务墓碑及账务事实；原音清理意图提交后由既有维护器回收容量。
"""

import json
from typing import Any

from app.modules.commerce.public import MeetingFiles
from app.modules.commerce.domain import CommerceError
from .domain import WorkspaceError, require
from .task_flow import TaskFlow
from .meeting_derivatives import invalidate_meeting_vectors


class MeetingLifecycle:
    def __init__(self, flow: TaskFlow):
        self.flow, self.ws = flow, flow.workspace

    def meeting(self, identifier: str) -> dict[str, Any]:
        """先锁本人作用域再读版本；其它企业、其它人及墓碑一律不可见。"""
        self.ws.store.lock()
        row = self.ws.store.get("Task", identifier)
        require(
            row["kind"] == "meeting" and row["status"] != "deleted", 404, "not_found", "会议不存在或已删除"
        )
        return row

    def rename(self, identifier: str, version: int, title: str) -> dict[str, Any]:
        """只更新显示别名，不改执行标题、来源、预算或生成正文。

        活动执行及未知用量先处理再更名。HTTP DTO 已限制标题长度；版本冲突不
        自动重放，调用方刷新后由本人重新确认。与 worker 共用同一所有者锁。
        """
        self.ws.writable()
        row = self.meeting(identifier)
        require(row["version"] == version, 409, "version_conflict", "会议已变更，请刷新")
        require(
            row["status"] not in {"queued", "running"} and row["data"].get("execution_status") != "unknown",
            409,
            "meeting_busy",
            "请先处理正在执行或待核对的任务",
        )
        row = self.ws.store.change("Task", identifier, version, {**row["data"], "display_title": title})
        self.invalidate_shares(identifier)
        invalidate_meeting_vectors(self.flow.access.session, self.flow.access.actor, identifier)
        return self.flow.visible(row)

    def invalidate_shares(self, identifier: str) -> None:
        """调用者已持本人锁；源更名/删除同事务失效且清除公开快照正文。

        不删除令牌摘要或失效事实，管理列表仍可核对；不会处理其他会议或对话。
        原音独立删除与同意变化另由每次匿名读取的来源门面即时阻断。
        """
        for share in self.ws.store.rows("Share", status="active"):
            if share["data"].get("source_kind") == "meeting" and share["data"].get("task_id") == identifier:
                self.ws.store.change(
                    "Share",
                    share["id"],
                    share["version"],
                    {**share["data"], "document": {}},
                    "source_deleted",
                )

    def remove(self, identifier: str, version: int) -> dict[str, Any]:
        """同事务清结果、失效租约并登记原音删除，失败整体回滚。

        外发后的删除不证明供应商停止，原账本继续待核对；不释放未知费用。
        同一原音的其它任务立即因源文件不再 ready 而不可读取；不删除其它任务
        及其独立账务。客户端已明确确认这项影响。物理音频清理不在请求内执行。
        """
        self.ws.writable()
        row = self.meeting(identifier)
        require(row["version"] == version, 409, "version_conflict", "会议已变更，请刷新")
        if "execution_version" in row["data"]:
            self.flow.execution.purge(identifier)
            # 来源属于不可变执行意图，不能从 HTTP 或可变展示字段指定删除对象。
            refs = self.flow.execution.cleanup_sources(identifier)
            for ref in refs:
                if ref.kind == "audio":
                    try:
                        MeetingFiles(self.flow.access.session, self.flow.access.actor).remove(
                            identifier, ref.id
                        )
                    except CommerceError as exc:
                        raise WorkspaceError(
                            exc.status, exc.code, "会议原音清理未确认，请刷新后核对"
                        ) from None
            row = self.ws.store.get("Task", identifier)
        self.ws.store.change(
            "Task",
            identifier,
            row["version"],
            {**row["data"], "result": None, "display_title": ""},
            "deleted",
        )
        self.invalidate_shares(identifier)
        invalidate_meeting_vectors(self.flow.access.session, self.flow.access.actor, identifier)
        return {"id": identifier, "status": "deleted"}

    def export(self, identifier: str) -> dict[str, str]:
        """导出当前仍授权的已完成结果；不包含对象路径、令牌、费用或上传清单。

        明确返回普通文本供本人预览后再分享，不生成匿名链接、不上传副本。
        来源失效时 visible 会屏蔽结果，导出不能绕过同意/来源代次检查。
        """
        row = self.flow.visible(self.meeting(identifier))
        result = row["data"].get("result")
        require(
            row["status"] == "succeeded" and isinstance(result, dict),
            409,
            "meeting_not_ready",
            "会议尚未完成或来源已失效，暂不能导出",
        )
        assert isinstance(result, dict)
        document = {
            "title": row["data"]["title"],
            "generated_at": result.get("generated_at"),
            "sections": result.get("sections", []),
            "action_items": result.get("action_items", []),
            "transcript": result.get("transcript", {}).get("segments", []),
        }
        return {
            "filename": "meeting.txt",
            "media_type": "text/plain",
            "content": json.dumps(document, ensure_ascii=False, indent=2),
        }
