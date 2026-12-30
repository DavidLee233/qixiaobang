"""行动中心 HTTP 入口。复用统一会话、授权守卫、事务和错误响应。"""

from collections.abc import Generator
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from app.core import Principal, db, principal
from app.modules.matters.domain import MatterError

from .application import Actions
from .domain import ActionError, ActionStatus, Deadline
from .infrastructure import Repository
from .schemas import ActionPageResponse, ActionResponse, ActionUpdate, AssigneesResponse, Dispatch, Identifier

router = APIRouter(prefix="/actions", tags=["business-actions"])


def service(
    response: Response, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Generator[Actions, None, None]:
    """禁止共享缓存展示上次登录的执行凭证。业务失败继续抛给事务依赖回滚。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        yield Actions(Repository(session, actor))
    except (ActionError, MatterError) as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc


Service = Annotated[Actions, Depends(service)]


@router.get("", response_model=ActionPageResponse)
def list_actions(
    s: Service,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(20, ge=1, le=100),
    matter_id: Identifier | None = None,
    status: ActionStatus | None = None,
    deadline: Deadline | None = None,
) -> dict[str, Any]:
    return {"data": s.listing(page, page_size, matter_id, status, deadline)}


@router.get("/{action_id}/assignees", response_model=AssigneesResponse)
def successors(s: Service, action_id: Identifier) -> dict[str, Any]:
    return {"data": s.successors(action_id)}


@router.get(
    "/{action_id}/evidence/{version}",
    response_class=Response,
    responses={
        200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
def download(
    s: Service, action_id: Identifier, version: Annotated[int, Path(ge=1, le=2147483646)]
) -> Response:
    # 始终强制下载，不允许浏览器把用户上传的 HTML 等内容当成本站页面执行。
    name, content = s.download(action_id, version)
    return Response(
        content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/assignees", response_model=AssigneesResponse)
def action_assignees(
    s: Service, matter_id: Identifier, matter_version: int = Query(ge=1, le=2147483646)
) -> dict[str, Any]:
    return {"data": s.assignees(matter_id, matter_version)}


@router.get("/{action_id}", response_model=ActionResponse)
def action_detail(s: Service, action_id: Identifier) -> dict[str, Any]:
    return {"data": s.read(action_id)}


@router.post("", response_model=ActionResponse)
def dispatch_action(s: Service, body: Dispatch) -> dict[str, Any]:
    return {"data": s.dispatch(body)}


@router.post("/{action_id}/events", response_model=ActionResponse)
def action_event(s: Service, action_id: Identifier, body: ActionUpdate) -> dict[str, Any]:
    return {"data": s.update(action_id, body)}
