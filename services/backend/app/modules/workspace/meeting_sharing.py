"""会议交付用例：当前授权投影、预览确认、最小匿名能力与逐次来源重验。

匿名能力只授予一份本人明确确认的有期限快照，不等于该用户的登录凭据。
数据库受限函数只定位能力所属行，随后在同一事务的本人 RLS 作用域内重读、
持锁并通过既有执行门面检查原音、身份及同意代次；不返回内部定位、原音或费用。
所有写入由请求事务提交，失败整体回滚；不调用模型，不创建或扣除业务预算。
"""

from datetime import timedelta
import hashlib
import hmac
import json
import re
import secrets
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.task_execution.public import ExecutionError
from .domain import WorkspaceError, instant, now, require
from .meeting_lifecycle import MeetingLifecycle
from .task_flow import TaskFlow

MAX_DOCUMENT_BYTES = 256 * 1024


def document_digest(document: dict[str, Any]) -> str:
    """稳定摘要只用于预览版本核对；它不是匿名访问凭据或内容签名。"""
    return hashlib.sha256(
        json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def project_meeting(flow: TaskFlow, identifier: str, include_transcript: bool = False) -> dict[str, Any]:
    """从当前合法成果构建白名单，绝不直接公开 Task.data 或提供方返回包。

    历史标题占位任务没有可复核的执行意图，不能发布。默认剔除逐字稿；来源
    ID 仅保留成果内 t1 等引用，不包含文件 ID、对象路径、提供方或内部提示词。
    体积超界明确拒绝，不能悄悄截断用户已确认的会议内容。
    """
    require(type(include_transcript) is bool, 422, "invalid_selection", "请选择分享内容")
    source = MeetingLifecycle(flow).meeting(identifier)
    require("execution_version" in source["data"], 409, "meeting_not_ready", "会议尚无可交付成果")
    row = flow.visible(source)
    result = row["data"].get("result")
    require(
        row["status"] == "succeeded" and isinstance(result, dict),
        409,
        "meeting_not_ready",
        "会议未完成或来源已失效",
    )
    assert isinstance(result, dict)
    sections, actions = result.get("sections"), result.get("action_items")
    segments = result.get("transcript", {}).get("segments", [])
    require(
        isinstance(sections, list)
        and 0 < len(sections) <= 16
        and isinstance(actions, list)
        and len(actions) <= 64
        and isinstance(segments, list)
        and len(segments) <= 512,
        422,
        "invalid_meeting_document",
        "会议成果结构不完整或过大",
    )
    assert isinstance(sections, list) and isinstance(actions, list)
    require(
        all(
            isinstance(item, dict)
            and isinstance(item.get("heading"), str)
            and isinstance(item.get("body"), str)
            for item in sections
        )
        and all(
            isinstance(item, dict)
            and isinstance(item.get("action"), str)
            and all(item.get(key) is None or isinstance(item[key], str) for key in ("owner", "due_at"))
            for item in actions
        )
        and all(
            isinstance(item, dict)
            and isinstance(item.get("content"), str)
            and isinstance(item.get("segment_id"), str)
            and type(item.get("start_ms")) is int
            and type(item.get("end_ms")) is int
            and 0 <= item["start_ms"] <= item["end_ms"]
            and (item.get("speaker_label") is None or isinstance(item["speaker_label"], str))
            for item in segments
        ),
        422,
        "invalid_meeting_document",
        "会议成果结构不完整",
    )
    require(
        all(
            isinstance(item.get("source_ids"), list)
            and all(
                isinstance(source_id, str) and re.fullmatch(r"t[1-9][0-9]{0,4}", source_id)
                for source_id in item["source_ids"]
            )
            for item in sections + actions
        ),
        422,
        "invalid_meeting_document",
        "会议依据片段格式不完整",
    )
    document = {
        "title": row["data"]["title"],
        "generated_at": result.get("generated_at"),
        "sections": [{key: item.get(key) for key in ("heading", "body", "source_ids")} for item in sections],
        "action_items": [
            {key: item.get(key) for key in ("action", "owner", "due_at", "source_ids")} for item in actions
        ],
        "transcript": [
            {key: item.get(key) for key in ("segment_id", "start_ms", "end_ms", "content", "speaker_label")}
            for item in segments
        ]
        if include_transcript
        else [],
    }
    require(
        len(json.dumps(document, ensure_ascii=False).encode("utf-8")) <= MAX_DOCUMENT_BYTES,
        422,
        "meeting_document_too_large",
        "会议内容过大，请使用文本导出",
    )
    return {"version": row["version"], "digest": document_digest(document), "document": document}


class MeetingSharing:
    def __init__(self, flow: TaskFlow):
        self.flow, self.ws = flow, flow.workspace

    def preview(self, identifier: str, include_transcript: bool = False) -> dict[str, Any]:
        return project_meeting(self.flow, identifier, include_transcript)

    def create(
        self,
        identifier: str,
        version: int,
        digest: str,
        include_transcript: bool,
        expires_at: str,
        confirmed: bool,
    ) -> dict[str, Any]:
        """持本人锁核对所见快照后发布；丢回执不能自动重复创建或推测成功。

        令牌仅生成一次并返回本次响应，持久层只保存其 SHA-256。来源、标题或
        选择发生变化即拒绝旧预览。用户需要重新阅读预览后再确认公开。
        """
        self.ws.writable()
        require(confirmed is True, 422, "confirmation_required", "请确认公开这份会议内容")
        expires, current = instant(expires_at), now()
        require(
            current < expires <= current + timedelta(days=30),
            422,
            "invalid_expiration",
            "有效期须在未来30天以内",
        )
        preview = self.preview(identifier, include_transcript)
        require(
            preview["version"] == version and hmac.compare_digest(preview["digest"], digest),
            409,
            "meeting_preview_changed",
            "会议已变化，请重新预览并确认",
        )
        token = secrets.token_urlsafe(32)
        row = self.ws.store.add(
            "Share",
            {
                "source_kind": "meeting",
                "task_id": identifier,
                "task_version": version,
                "include_transcript": include_transcript,
                "digest": digest,
                "document": preview["document"],
                "expires_at": expires.isoformat(),
            },
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
        )
        return {**row, "token": token, "public_path": f"/api/v1/public/meeting-shares/{token}"}


def meeting_capability(session: Session, token: str) -> dict[str, str] | None:
    """只读受限 PG 能力入口，无 SQLite 或通用私表查询回退。

    qxb.share 事务局部参数必须与函数实参一致；函数固定 search_path，并只授予
    qxb_runtime EXECUTE。返回值仅供下方受信组合根使用，绝不能作为 HTTP 响应。
    """
    require(
        session.get_bind().dialect.name == "postgresql",
        501,
        "public_share_unconfigured",
        "匿名会议分享尚未完成部署",
    )
    digest = hashlib.sha256(token.encode()).hexdigest()
    session.execute(text("SELECT set_config('qxb.share',:digest,true)"), {"digest": digest})
    installed = session.scalar(
        text("SELECT to_regprocedure('public.qxb_meeting_share_capability(text)') IS NOT NULL")
    )
    require(bool(installed), 501, "public_share_unconfigured", "匿名会议分享尚未完成部署")
    return cast(
        dict[str, str] | None,
        session.scalar(text("SELECT public.qxb_meeting_share_capability(:digest)"), {"digest": digest}),
    )


def read_public_meeting(session: Session, token: str) -> dict[str, Any]:
    """能力仅可读取其确切快照；不继承运营权限、不建立登录会话。

    定位后再锁、再读 Share，避免函数初次查询与并发撤销之间的旧行竞态。
    旧快照还必须与当前成果/宿主版本完全一致。撤回后再同意仍由执行指纹
    拒绝旧成果。业务不可用统一410；数据库故障继续抛出，不能伪装成删源。
    """
    require(bool(re.fullmatch(r"[A-Za-z0-9_-]{20,100}", token)), 404, "not_found", "分享不存在")
    capability = meeting_capability(session, token)
    require(capability is not None, 410, "share_unavailable", "分享已失效")
    assert capability is not None
    from app.operations import context

    actor = Principal(capability["owner_id"], capability["tenant_id"], "member")
    ws = context(session, actor)
    ws.store.lock()
    try:
        row = ws.store.get("Share", capability["id"])
        data = row["data"]
        require(
            hmac.compare_digest(row["token_hash"], hashlib.sha256(token.encode()).hexdigest())
            and row["status"] == "active"
            and data.get("source_kind") == "meeting"
            and instant(data["expires_at"]) > now(),
            410,
            "share_unavailable",
            "分享已失效",
        )
        preview = project_meeting(TaskFlow(session, actor, ws), data["task_id"], data["include_transcript"])
        require(
            preview["version"] == data["task_version"]
            and preview["digest"] == data["digest"]
            and document_digest(data["document"]) == data["digest"],
            410,
            "share_unavailable",
            "分享已失效",
        )
        return {"document": preview["document"], "expires_at": data["expires_at"]}
    except (WorkspaceError, ExecutionError):
        raise WorkspaceError(410, "share_unavailable", "分享已失效") from None
