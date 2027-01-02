"""HTTP 组合入口：鉴权/DTO/响应转换，业务规则由应用服务执行。

公开分享经受限数据库能力读取；业务异常转换成HTTPException，core.db看到异常
后回滚，而不是以成功返回值提交半份事务。此模块导出的router由main统一注册。
"""

import os
import hashlib
from html import escape
from typing import Annotated, Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.core import Principal, bearer, db, engine, principal
from app.identity import authenticate
from app.operations import context
from app.modules.task_execution.playback import AudioPlayback
from .public import TaskExecutionAccess
from . import dto
from .application import LEGAL, LEGAL_VERSION, Workspace, page as paginate
from .domain import WorkspaceError, require
from .infrastructure import IdentityAdapter, Repository, public_read, validate_avatar
from .task_flow import TaskFlow
from .meeting_sharing import MeetingSharing, read_public_meeting
from .meeting_pdf import MeetingPDF
from .report_sharing import ReportSharing, read_public_report
from .report_export import ReportExport
from .report_archive import ReportArchives
from app.modules.task_execution.public import ExecutionError, SourceRef


class WorkspaceRoute(APIRoute):
    def get_route_handler(self) -> Callable[..., Any]:
        original = super().get_route_handler()

        async def handle(request: Request) -> Any:
            try:
                return await original(request)
            except WorkspaceError as error:
                raise HTTPException(error.status, {"code": error.code, "message": error.message}) from error
            except ExecutionError as error:
                raise HTTPException(
                    error.status, {"code": error.code, "message": "任务无法处理，请检查来源或当前状态"}
                ) from error

        return handle


router = APIRouter(tags=["workspace"], route_class=WorkspaceRoute)


def service(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Workspace:
    from app.account_cleanup import redact_ai_data

    return Workspace(
        Repository(session, actor.tenant_id, actor.user_id),
        Repository(session, actor.tenant_id, ""),
        actor.role,
        IdentityAdapter(session, actor.user_id),
        lambda file_id: validate_avatar(session, actor, file_id),
        account_cleaner=lambda: redact_ai_data(session, actor),
    )


Service = Annotated[Workspace, Depends(service)]


def task_flow(actor: Principal = Depends(principal), session: Session = Depends(db)) -> TaskFlow:
    return TaskFlow(session, actor, service(actor, session))


Flow = Annotated[TaskFlow, Depends(task_flow)]


def audio_playback() -> AudioPlayback:
    """只读回听组合根；独立短事务不能依赖请求级 core.db/principal 长事务。

    认证在用例的每次短事务内执行，且每次复用 operations.context 设置 RLS。
    构造不连接数据库、不读取音频或厂商配置；测试可仅替换本组合依赖。
    """
    return AudioPlayback(lambda: Session(engine), authenticate, context, TaskExecutionAccess)


def audio_token(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    """仅提取 Bearer；不另开请求级 Session，实际会话鉴权归每次短事务。"""
    if credentials is None:
        raise HTTPException(401, "请先登录")
    return credentials.credentials


Playback = Annotated[AudioPlayback, Depends(audio_playback)]
AudioToken = Annotated[str, Depends(audio_token)]


def meeting_pdf() -> MeetingPDF:
    """独立短事务组合根；不能注入请求级 principal/db 而跨渲染持有事务。"""
    return MeetingPDF(lambda: Session(engine), authenticate, context)


PDFDelivery = Annotated[MeetingPDF, Depends(meeting_pdf)]


def report_export() -> ReportExport:
    """独立短事务导出；排版前后重新认证，不复用请求级长事务依赖。"""
    return ReportExport(lambda: Session(engine), authenticate, context)


ReportDelivery = Annotated[ReportExport, Depends(report_export)]
AUDIO_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Disposition": 'inline; filename="audio.wav"',
}


def generation(kind: str, body: dto.GenerationInput, ws: Workspace, flow: TaskFlow) -> Any:
    if not body.sources:
        return flow.visible(ws.create_task(kind, body.title, body.request_key))
    require(body.confirmed, 422, "confirmation_required", "请确认所选来源用于此次生成")
    return flow.create(
        kind,
        body.title,
        body.request_key,
        tuple(SourceRef(item.kind, item.id, item.version) for item in body.sources),
    )


Page = Annotated[int, Query(ge=1)]
Size = Annotated[int, Query(ge=1, le=100)]


def ok(value: Any) -> dict[str, Any]:
    return {"data": value}


@router.get("/profile")
def get_profile(ws: Service) -> Any:
    return ok(ws.profile())


@router.put("/profile")
def put_profile(body: dto.ProfileInput, ws: Service) -> Any:
    return ok(ws.update_profile(body.model_dump(exclude={"version"}, exclude_unset=True), body.version))


@router.get("/company")
def get_company(ws: Service) -> Any:
    return ok(ws.company_summary())


@router.get("/company/draft")
def get_draft(ws: Service) -> Any:
    return ok(ws.draft())


@router.put("/company/draft/steps/{step}")
def put_draft(step: int, body: dto.DraftInput, ws: Service) -> Any:
    return ok(ws.update_draft(step, body.values, body.version))


@router.post("/company/publish")
def publish_company(body: dto.PublishInput, ws: Service) -> Any:
    return ok(ws.publish_company(body.draft_version, body.profile_version))


@router.get("/company/versions")
def company_versions(ws: Service) -> Any:
    return ok(ws.company_versions())


@router.get("/conversations")
def list_conversations(ws: Service, page: Page = 1, page_size: Size = 20) -> Any:
    return ok(ws.conversations(page, page_size))


@router.post("/conversations", status_code=201)
def create_conversation(body: dto.TitleInput, ws: Service) -> Any:
    return ok(ws.create_conversation(body.title))


@router.get("/conversations/{resource_id}")
def get_conversation(resource_id: str, ws: Service) -> Any:
    return ok(ws.conversation(resource_id))


# 微信 wx.request 不提供 PATCH。PUT 只替换会话唯一可编辑字段（标题），
# 与既有客户端共用本人校验、版本比较和事务；旧版本冲突仍返回 409。
@router.put("/conversations/{resource_id}", operation_id="replaceConversationTitle")
@router.patch("/conversations/{resource_id}")
def rename_conversation(resource_id: str, body: dto.RenameInput, ws: Service) -> Any:
    return ok(ws.edit_conversation(resource_id, body.version, body.title))


@router.delete("/conversations/{resource_id}")
def delete_conversation(resource_id: str, ws: Service, version: Annotated[int, Query(ge=1)]) -> Any:
    return ok(ws.edit_conversation(resource_id, version, None))


@router.get("/conversations/{resource_id}/messages")
def list_messages(resource_id: str, ws: Service, page: Page = 1, page_size: Size = 20) -> Any:
    return ok(ws.messages(resource_id, page, page_size))


@router.post("/conversations/{resource_id}/messages", status_code=201)
def append_message(resource_id: str, body: dto.MessageInput, ws: Service) -> Any:
    return ok(ws.append_message(resource_id, body.content, body.client_id))


@router.post("/conversations/{resource_id}/runs", status_code=201)
def chat_run(resource_id: str, body: dto.TaskInput, ws: Service) -> Any:
    ws.conversation(resource_id)
    key = hashlib.sha256(f"{resource_id}:{body.request_key}".encode()).hexdigest()
    return ok(ws.create_task("chat", body.title, key))


@router.get("/memories")
def list_memories(
    ws: Service,
    category: str | None = None,
    q: Annotated[str, Query(max_length=200)] = "",
    status: str | None = None,
    page: Page = 1,
    page_size: Size = 20,
) -> Any:
    return ok(ws.memories(category, q, status, page, page_size))


@router.post("/memories", status_code=201)
def create_memory(body: dto.MemoryCreate, ws: Service) -> Any:
    return ok(ws.save_memory(body.model_dump(exclude={"status"}), body.status))


@router.get("/memories/{resource_id}")
def get_memory(resource_id: str, ws: Service) -> Any:
    return ok(ws.memory(resource_id))


@router.put("/memories/{resource_id}")
def update_memory(resource_id: str, body: dto.MemoryUpdate, ws: Service) -> Any:
    return ok(
        ws.save_memory(body.model_dump(exclude={"version", "status"}), body.status, resource_id, body.version)
    )


@router.delete("/memories/{resource_id}")
def delete_memory(resource_id: str, ws: Service, version: Annotated[int, Query(ge=1)]) -> Any:
    return ok(ws.delete_memory(resource_id, version))


@router.get("/memories/{resource_id}/versions")
def memory_versions(resource_id: str, ws: Service) -> Any:
    return ok(ws.memory_versions(resource_id))


@router.get("/meetings")
def meetings(ws: Service, flow: Flow, status: str | None = None, page: Page = 1, page_size: Size = 20) -> Any:
    result = ws.tasks("meeting", status, page, page_size)
    result["items"] = [flow.visible(row) for row in result["items"]]
    return ok(result)


@router.post("/meetings", status_code=201)
def create_meeting(body: dto.MeetingInput, ws: Service, flow: Flow) -> Any:
    return ok(generation("meeting", body, ws, flow))


@router.post("/voice-transcriptions", status_code=201)
def create_voice_transcription(body: dto.VoiceInput, flow: Flow) -> Any:
    """本人确认才提交ASR-only意图；不发送问题或授权会议纪要。"""
    from .voice_flow import create_voice

    require(body.confirmed, 422, "confirmation_required", "请先确认短语音转写")
    return ok(
        create_voice(
            flow,
            body.title,
            body.request_key,
            SourceRef(body.source.kind, body.source.id, body.source.version),
        )
    )


@router.get("/voice-transcriptions")
def lookup_voice_transcription(
    flow: Flow, request_key: Annotated[str, Query(min_length=1, max_length=100)], response: Response
) -> Any:
    """写入结果未知时仅按本人原请求键找回，不枚举其它任务或重发供应商请求。"""
    from .voice_flow import lookup_voice

    response.headers["Cache-Control"] = "no-store"
    return ok(lookup_voice(flow, request_key))


@router.get("/reports")
def reports(ws: Service, flow: Flow, status: str | None = None, page: Page = 1, page_size: Size = 20) -> Any:
    result = ws.tasks("report", status, page, page_size)
    result["items"] = [flow.visible(row) for row in result["items"]]
    return ok(result)


# 微信原生请求使用 PUT 替换会议显示标题。两条路由共享本人授权、版本锁和
# 旧分享失效逻辑；不得通过 PUT 修改任务来源、执行状态或已结算的费用。
@router.put("/meetings/{resource_id}", operation_id="replaceMeetingTitle")
@router.patch("/meetings/{resource_id}")
def rename_meeting(resource_id: str, body: dto.RenameInput, flow: Flow) -> Any:
    from .meeting_lifecycle import MeetingLifecycle

    return ok(MeetingLifecycle(flow).rename(resource_id, body.version, body.title))


@router.delete("/meetings/{resource_id}")
def delete_meeting(resource_id: str, flow: Flow, version: Annotated[int, Query(ge=0)]) -> Any:
    from .meeting_lifecycle import MeetingLifecycle

    return ok(MeetingLifecycle(flow).remove(resource_id, version))


@router.get("/meetings/{resource_id}/export")
def export_meeting(resource_id: str, flow: Flow, response: Response) -> Any:
    from .meeting_lifecycle import MeetingLifecycle

    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return ok(MeetingLifecycle(flow).export(resource_id))


@router.post("/meetings/{resource_id}/delivery-preview")
def preview_meeting_delivery(
    resource_id: str, body: dto.MeetingDeliveryPreview, flow: Flow, response: Response
) -> Any:
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    return ok(MeetingSharing(flow).preview(resource_id, body.include_transcript))


@router.post("/meetings/{resource_id}/shares", status_code=201)
def create_meeting_share(
    resource_id: str, body: dto.MeetingShareCreate, flow: Flow, response: Response
) -> Any:
    response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    return ok(MeetingSharing(flow).create(resource_id, **body.model_dump()))


@router.get(
    "/meetings/{resource_id}/export.pdf",
    response_class=Response,
    responses={
        200: {
            "description": "当前授权会议的 PDF 副本",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def export_meeting_pdf(
    resource_id: str,
    token: AudioToken,
    delivery: PDFDelivery,
    version: Annotated[int, Query(ge=1)],
    digest: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    include_transcript: bool = False,
) -> Response:
    """PDF 二进制响应；每次交付重验当前身份与来源，不缓存私人导出物。"""
    value = delivery.read(token, resource_id, version, digest, include_transcript)
    return Response(
        value,
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="meeting.pdf"',
            "Referrer-Policy": "no-referrer",
        },
    )


@router.get("/public/meeting-shares/{token}", response_class=HTMLResponse)
def get_public_meeting_share(token: str, session: Session = Depends(db)) -> HTMLResponse:
    """匿名仅有令牌能力，无登录依赖；逐次校验后将纯文本安全排版成 HTML。"""
    payload = read_public_meeting(session, token)
    document = payload["document"]

    def paragraph(value: object) -> str:
        return "<p>" + escape(str(value or "")).replace("\n", "<br>") + "</p>"

    content = "<h1>" + escape(document["title"]) + "</h1>"
    content += paragraph("会议分享 · 有效期至 " + payload["expires_at"])
    content += paragraph("AI 生成内容，请核对事实。原音及私人背景不在此页面提供。")
    for section in document["sections"]:
        content += "<h2>" + escape(section["heading"]) + "</h2>" + paragraph(section["body"])
    content += "<h2>行动项</h2>"
    for action in document["action_items"]:
        content += paragraph(action["action"])
        content += paragraph(
            f"负责人：{action.get('owner') or '待确认'}；截止日期：{action.get('due_at') or '待确认'}"
        )
    if document["transcript"]:
        content += "<h2>逐字稿</h2>"
        for segment in document["transcript"]:
            content += paragraph(
                f"[{segment['start_ms'] / 1000:.3f}s - {segment['end_ms'] / 1000:.3f}s] "
                + (segment.get("speaker_label") or "说话人未标注")
            )
            content += paragraph(segment["content"])
    html = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>企小帮会议分享</title><style>"
        "body{max-width:760px;margin:32px auto;padding:0 22px;color:#282828;"
        "background:#faf9f6;font:16px/1.8 system-ui,sans-serif;overflow-wrap:anywhere}"
        "h1{font-size:28px}h2{font-size:20px;margin-top:30px;color:#79643f}"
        "</style><main>" + content + "</main></html>"
    )
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex, nofollow, noarchive",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        },
    )


@router.post("/reports", status_code=201)
def create_report(body: dto.ReportInput, ws: Service, flow: Flow) -> Any:
    if not body.report_sections:
        return ok(generation("report", body, ws, flow))
    # 非空大纲是新的多次调用意图，必须有明确来源及此次确认；不能借旧标题
    # 占位请求默认升级为16次外发。路由、Key、费用及游标仍只由服务端签发。
    require(body.confirmed and bool(body.sources), 422, "confirmation_required", "请确认报告章节及来源")
    return ok(
        flow.create(
            "report",
            body.title,
            body.request_key,
            tuple(SourceRef(s.kind, s.id, s.version) for s in body.sources),
            report_sections=tuple(body.report_sections),
        )
    )


@router.post("/reports/{resource_id}/delivery-preview")
def preview_report_delivery(
    resource_id: str, body: dto.ReportDeliveryPreview, flow: Flow, response: Response
) -> Any:
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    return ok(ReportSharing(flow).preview(resource_id, body.version, body.archived))


@router.get("/reports/{resource_id}/versions")
def report_versions(
    resource_id: str, flow: Flow, response: Response, page: Page = 1, page_size: Size = 20
) -> Any:
    """本人报告历史摘要；来源/授权失效只显示不可用编号，不返回原正文。"""
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    return ok(ReportArchives(flow).list(resource_id, page, page_size))


@router.post("/reports/{resource_id}/versions", status_code=201)
def archive_report(resource_id: str, body: dto.ReportArchiveCreate, flow: Flow, response: Response) -> Any:
    """显式审阅/确认后追加；同版本相同摘要重试幂等，服务器不生成新正文。"""
    response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    return ok(ReportArchives(flow).create(resource_id, **body.model_dump()))


@router.post("/reports/{resource_id}/shares", status_code=201)
def create_report_share(resource_id: str, body: dto.ReportShareCreate, flow: Flow, response: Response) -> Any:
    response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    return ok(ReportSharing(flow).create(resource_id, **body.model_dump()))


def report_attachment(value: bytes, format: str) -> Response:
    """固定安全文件名，不将用户标题放入响应头；浏览器及代理不能缓存私人副本。"""
    return Response(
        value,
        media_type="application/pdf" if format == "pdf" else "text/plain",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Disposition": f'attachment; filename="report.{format}"',
        },
    )


@router.get(
    "/reports/{resource_id}/export.pdf",
    response_class=Response,
    responses={
        200: {
            "description": "所选有效版本的报告 PDF 副本",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def export_report_pdf(
    resource_id: str,
    token: AudioToken,
    delivery: ReportDelivery,
    version: Annotated[int, Query(ge=1)],
    digest: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    archived: bool = False,
) -> Response:
    return report_attachment(delivery.read(token, resource_id, version, digest, "pdf", archived), "pdf")


@router.get(
    "/reports/{resource_id}/export.txt",
    response_class=Response,
    responses={
        200: {
            "description": "所选有效版本的报告 UTF-8 文本副本",
            "content": {"text/plain": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def export_report_text(
    resource_id: str,
    token: AudioToken,
    delivery: ReportDelivery,
    version: Annotated[int, Query(ge=1)],
    digest: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    archived: bool = False,
) -> Response:
    return report_attachment(delivery.read(token, resource_id, version, digest, "txt", archived), "txt")


@router.get("/public/report-shares/{token}", response_class=HTMLResponse)
def get_public_report_share(token: str, session: Session = Depends(db)) -> HTMLResponse:
    """匿名能力仅返回已确认报告版本，纯文本转义且禁止脚本、外链资源和缓存。"""
    payload = read_public_report(session, token)
    document = payload["document"]

    def paragraph(value: object) -> str:
        return "<p>" + escape(str(value or "")).replace("\n", "<br>") + "</p>"

    content = "<h1>" + escape(document["title"]) + "</h1>"
    content += paragraph(f"报告版本：{document['report_version']} · 有效期至 {payload['expires_at']}")
    content += paragraph("AI 生成内容，请核对事实。来源原文、内部定位和账务不在此页面提供。")
    content += paragraph("生成时间：" + document["generated_at"])
    for section in document["sections"]:
        content += "<h2>" + escape(section["heading"]) + "</h2>" + paragraph(section["body"])
        content += paragraph("依据片段：" + "、".join(section["source_ids"]))
    content += "<h2>引用版本</h2>"
    for source in document["sources"]:
        content += paragraph(
            f"{source['source_id']} · {source['label']} · 版本 {source['version']} · 观察时间：{source['observed_at']}"
        )
    return HTMLResponse(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>企小帮报告分享</title><style>body{max-width:760px;margin:32px auto;padding:0 22px;"
        "color:#282828;background:#faf9f6;font:16px/1.8 system-ui,sans-serif;overflow-wrap:anywhere}"
        "h1{font-size:28px}h2{font-size:20px;margin-top:30px;color:#79643f}</style><main>"
        + content
        + "</main></html>",
        headers={
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex, nofollow, noarchive",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        },
    )


@router.get("/tasks/{resource_id}")
def task_detail(resource_id: str, ws: Service, flow: Flow, response: Response) -> Any:
    response.headers["Cache-Control"] = "no-store"
    return ok(flow.visible(ws.store.get("Task", resource_id)))


@router.head("/tasks/{resource_id}/audio", operation_id="headTaskAudio", response_class=Response)
def head_task_audio(
    resource_id: str,
    token: AudioToken,
    playback: Playback,
    segment_index: Annotated[int, Query(ge=0, le=23)] = 0,
) -> Response:
    """当前授权的轻量探测；长度来自 ready manifest，不聚合字节，不写探测证据。"""
    length = playback.head(token, resource_id, segment_index)
    return Response(media_type="audio/wav", headers={**AUDIO_HEADERS, "Content-Length": str(length)})


@router.get(
    "/tasks/{resource_id}/audio",
    operation_id="getTaskAudio",
    response_class=Response,
    responses={200: {"content": {"audio/wav": {"schema": {"type": "string", "format": "binary"}}}}},
)
def get_task_audio(
    resource_id: str,
    token: AudioToken,
    playback: Playback,
    segment_index: Annotated[int, Query(ge=0, le=23)] = 0,
) -> Response:
    """仅转换已双次验权的 PCM WAV；固定文件名，响应不含源路径/URL/对象引用。"""
    return Response(
        playback.read(token, resource_id, segment_index), media_type="audio/wav", headers=AUDIO_HEADERS
    )


@router.post("/tasks/{resource_id}/retry")
def retry_task(resource_id: str, body: dto.Version, flow: Flow) -> Any:
    return ok(flow.retry(resource_id, body.version))


@router.post("/tasks/{resource_id}/cancel")
def cancel_task(resource_id: str, body: dto.Version, flow: Flow) -> Any:
    return ok(flow.cancel(resource_id, body.version))


@router.post("/shares/preview")
def preview_share(body: dto.SharePreview, ws: Service) -> Any:
    return ok(ws.preview_share(body.conversation_id, body.message_ids))


@router.post("/shares", status_code=201)
def create_share(body: dto.ShareCreate, ws: Service) -> Any:
    return ok(ws.create_share(body.conversation_id, body.message_ids, body.expires_at))


@router.get("/shares")
def list_shares(ws: Service, status: str | None = None, page: Page = 1, page_size: Size = 20) -> Any:
    return ok(ws.shares(status, page, page_size))


@router.post("/shares/{resource_id}/revoke")
def revoke_share(resource_id: str, ws: Service) -> Any:
    return ok(ws.revoke_share(resource_id))


def share_html(payload: dict[str, Any]) -> HTMLResponse:
    """所有角色/正文使用HTML转义，禁止脚本、外部资源、表单、iframe和缓存。

    不执行Markdown或URL自动链接，避免隐藏私有引用或攻击性HTML变成可执行内容。
    """
    content = "".join(
        f"<article><strong>{escape(str(message['role']))}</strong><pre>{escape(str(message['content']))}</pre></article>"
        for message in payload["messages"]
    )
    html = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>企小帮分享</title><body><h1>企小帮分享</h1>'
        + content
        + "</body></html>"
    )
    return HTMLResponse(
        html,
        headers={
            "Cache-Control": "no-store, private",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        },
    )


@router.get("/public/shares/{token}", response_class=HTMLResponse)
def public_share(token: str, session: Session = Depends(db)) -> HTMLResponse:
    require(20 <= len(token) <= 100, 404, "not_found", "分享不存在")
    payload = public_read(session, token)
    require(payload is not None, 410, "share_unavailable", "分享不存在、已到期或已撤销")
    assert payload is not None
    return share_html(payload)


@router.get("/intelligence/settings")
def watch_settings(ws: Service) -> Any:
    return ok(ws.watch_settings())


@router.put("/intelligence/settings")
def update_watch_settings(body: dto.WatchInput, ws: Service) -> Any:
    return ok(ws.update_watch_settings(body.model_dump(exclude={"version"}), body.version))


@router.get("/intelligence/topics")
def topics(ws: Service, page: Page = 1, page_size: Size = 20) -> Any:
    return ok(ws.topics(page, page_size))


@router.get("/intelligence/association", operation_id="getIntelligenceAssociation")
def intelligence_association(ws: Service) -> Any:
    return ok(ws.intelligence_association())


@router.put("/intelligence/association", operation_id="updateIntelligenceAssociation")
def update_intelligence_association(body: dto.IntelligenceAssociationInput, ws: Service) -> Any:
    return ok(
        ws.update_intelligence_association(
            body.model_dump(exclude={"version", "confirmed"}), body.version, body.confirmed
        )
    )


@router.post("/intelligence/topic-candidates/{resource_id}/review")
def review_topic(resource_id: str, body: dto.TopicReview, ws: Service) -> Any:
    return ok(ws.review_topic(resource_id, body.version, body.decision, body.confirmed))


@router.post("/intelligence/topics", status_code=201)
def add_topic(body: dto.TopicInput, ws: Service) -> Any:
    return ok(ws.save_topic(body.text, body.enabled))


@router.put("/intelligence/topics/{resource_id}")
def update_topic(resource_id: str, body: dto.TopicUpdate, ws: Service) -> Any:
    return ok(ws.save_topic(body.text, body.enabled, resource_id, body.version))


@router.delete("/intelligence/topics/{resource_id}")
def delete_topic(resource_id: str, ws: Service, version: Annotated[int, Query(ge=1)]) -> Any:
    return ok(ws.delete_topic(resource_id, version))


@router.post("/intelligence/scan", status_code=201)
def scan(body: dto.GenerationInput, ws: Service, flow: Flow) -> Any:
    return ok(generation("intelligence", body, ws, flow))


@router.get("/intelligence/tasks")
def intelligence_tasks(
    ws: Service, flow: Flow, status: str | None = None, page: Page = 1, page_size: Size = 20
) -> Any:
    """手动扫描的持久历史；本人范围内分页，逐条复核来源后才返回成果。"""
    result = ws.tasks("intelligence", status, page, page_size)
    result["items"] = [flow.visible(row) for row in result["items"]]
    return ok(result)


@router.get("/notifications")
def notifications(ws: Service, flow: Flow, unread: bool = False, page: Page = 1, page_size: Size = 20) -> Any:
    result = ws.notifications(unread, page, page_size)
    result["items"] = [flow.notification(row) for row in result["items"]]
    return ok(result)


@router.get("/notifications/{resource_id}")
def notification_detail(resource_id: str, ws: Service, flow: Flow) -> Any:
    return ok(flow.notification(ws.store.get("Notification", resource_id)))


@router.post("/notifications/{resource_id}/read")
def read_notification(resource_id: str, ws: Service, flow: Flow) -> Any:
    row = flow.notification(ws.store.get("Notification", resource_id))
    require(row["data"].get("available") is not False, 409, "notification_unavailable", "该提醒已失效")
    return ok(flow.notification(ws.mark_notification(resource_id)))


@router.get("/settings/legal/{kind}")
def legal(kind: str) -> Any:
    require(kind in LEGAL, 404, "not_found", "协议不存在")
    return ok({"kind": kind, "version": LEGAL_VERSION, "content": LEGAL[kind]})


@router.get("/settings/consent")
def consent(ws: Service) -> Any:
    return ok(ws.consent())


@router.put("/settings/consent")
def accept_consent(body: dto.ConsentInput, ws: Service) -> Any:
    return ok(ws.accept_consent(body.legal_version, body.version))


@router.post("/settings/consent/withdraw")
def withdraw_consent(ws: Service) -> Any:
    return ok(ws.withdraw_consent())


@router.get("/settings/feedback")
def feedback_list(ws: Service, page: Page = 1, page_size: Size = 20) -> Any:
    return ok(paginate(ws.store.rows("Feedback"), page, page_size))


@router.post("/settings/feedback", status_code=201)
def feedback(body: dto.FeedbackInput, ws: Service) -> Any:
    return ok(ws.feedback(body.content, body.contact))


@router.post("/settings/diagnostics/preview")
def diagnostic_preview(body: dto.DiagnosticInput, ws: Service) -> Any:
    return ok(ws.diagnostic_preview(body.entries))


@router.post("/settings/diagnostics", status_code=201)
def diagnostic_submit(body: dto.DiagnosticSubmit, ws: Service) -> Any:
    return ok(ws.submit_diagnostics(body.entries, body.confirmed))


@router.get("/settings/account-deletion")
def deletion_status(ws: Service) -> Any:
    return ok(ws.store.rows("DeletionRequest"))


@router.post("/settings/account-deletion", status_code=202)
def delete_account(body: dto.DeleteAccountInput, ws: Service) -> Any:
    return ok(ws.request_deletion(body.confirmation_password))


@router.get("/settings/version")
def version() -> Any:
    return ok(
        {
            "product": "企小帮",
            "version": os.environ.get("QXB_VERSION", "unconfigured"),
            "build": os.environ.get("QXB_BUILD", "unconfigured"),
            "phase": 3,
        }
    )


@router.get("/devices")
def devices(ws: Service) -> Any:
    return ok({"status": "blocked", "devices": [], "reason": "device_provider_not_connected"})


@router.post("/devices/bind")
@router.post("/voice/transcribe")
def unavailable(ws: Service) -> Any:
    raise WorkspaceError(501, "external_provider_not_connected", "外部能力尚未接通")
