"""行动下的经营复盘 HTTP 入口。沿用认证、隐私写守卫和请求事务，所有敏感结果禁止缓存。"""

from collections.abc import Generator
from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.actions.domain import ActionError
from app.modules.matters.domain import MatterError
from app.modules.workspace.domain import WorkspaceError
from .application import Reviews
from .domain import ReviewError
from .infrastructure import Repository
from .schemas import ReviewResponse, SaveReview, ResolveReview

router = APIRouter(prefix="/actions/{action_id}/review", tags=["business-reviews"])


def service(
    response: Response, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Generator[Reviews, None, None]:
    """统一保留业务错误码；异常必须向事务依赖传播，避免确认失败却写入了记忆。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        yield Reviews(Repository(session, actor))
    except (ReviewError, ActionError, MatterError, WorkspaceError) as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc


Service = Annotated[Reviews, Depends(service)]


@router.get("", response_model=ReviewResponse)
def get_business_review(action_id: str, s: Service) -> dict[str, Any]:
    return {"data": s.read(action_id)}


@router.post("", response_model=ReviewResponse)
def save_business_review(action_id: str, body: SaveReview, s: Service) -> dict[str, Any]:
    return {"data": s.write(action_id, body)}


@router.post("/confirm", response_model=ReviewResponse)
def confirm_business_lesson(action_id: str, body: ResolveReview, s: Service) -> dict[str, Any]:
    return {"data": s.write(action_id, body, "confirm")}


@router.post("/dismiss", response_model=ReviewResponse)
def dismiss_business_lesson(action_id: str, body: ResolveReview, s: Service) -> dict[str, Any]:
    return {"data": s.write(action_id, body, "dismiss")}
