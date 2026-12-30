"""经营经验 HTTP 入口。所有返回禁止客户端共享缓存，授权或并发错误交由统一异常处理回滚。"""

from collections.abc import Generator
from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.actions.domain import ActionError
from app.modules.matters.domain import MatterError
from app.modules.reviews.domain import ReviewError
from .application import Lessons
from .domain import LessonError, View
from .infrastructure import Repository
from .schemas import Assign, Directory, Handle, Identifier, Listing, Result, Submit

router = APIRouter(prefix="/lessons", tags=["business-lessons"])


def service(
    response: Response, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Generator[Lessons, None, None]:
    response.headers["Cache-Control"] = "no-store"
    try:
        yield Lessons(Repository(session, actor))
    except (LessonError, ReviewError, ActionError, MatterError) as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc


Service = Annotated[Lessons, Depends(service)]


@router.get("", response_model=Listing)
def list_lessons(
    s: Service,
    view: View = "library",
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(20, ge=1, le=100),
    q: str = Query("", max_length=100),
) -> dict[str, Any]:
    return {"data": s.listing(view, page, page_size, q)}


@router.post("", response_model=Result)
def submit_lesson(body: Submit, s: Service) -> dict[str, Any]:
    return {"data": s.submit(body)}


@router.get("/departments", response_model=Directory)
def list_lesson_departments(s: Service) -> dict[str, Any]:
    return {"data": s.members()}


@router.post("/departments", response_model=Directory)
def assign_lesson_department(body: Assign, s: Service) -> dict[str, Any]:
    return {"data": s.members(body)}


@router.get("/{lesson_id}", response_model=Result)
def read_lesson(lesson_id: Identifier, s: Service) -> dict[str, Any]:
    return {"data": s.read(lesson_id)}


@router.post("/{lesson_id}", response_model=Result)
def process_lesson(lesson_id: Identifier, body: Handle, s: Service) -> dict[str, Any]:
    return {"data": s.handle(lesson_id, body)}
