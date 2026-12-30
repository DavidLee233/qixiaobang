"""经营事项 HTTP 入口。身份、工作区写守卫和事务统一复用核心依赖。"""

from collections.abc import Generator
from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.workspace.domain import WorkspaceError
from .application import Matters
from .domain import Kind, MatterError
from .infrastructure import Repository
from .schemas import (
    Change,
    Create,
    Decide,
    Edit,
    Identifier,
    MatterApproversResponse,
    MatterPageResponse,
    MatterResponse,
    Submit,
)

router = APIRouter(prefix="/matters", tags=["business-matters"])


def service(
    response: Response, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Generator[Matters, None, None]:
    """不要在异常分支返回正常响应；依赖栈须感知错误并回滚。"""
    # 共享权限可随作者撤回或重新修订而变化，历史快照也不能从 HTTP 缓存复用。
    response.headers["Cache-Control"] = "no-store"
    try:
        yield Matters(Repository(session, actor))
    except (MatterError, WorkspaceError) as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc


Service = Annotated[Matters, Depends(service)]


@router.get("", response_model=MatterPageResponse)
def list_matters(
    s: Service,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(20, ge=1, le=100),
    source_kind: Kind | None = None,
    source_id: Identifier | None = None,
) -> dict[str, Any]:
    return {"data": s.listing(page, page_size, source_kind, source_id)}


@router.get("/approvers", response_model=MatterApproversResponse)
def matter_approvers(s: Service) -> dict[str, Any]:
    return {"data": s.approvers()}


@router.get("/{matter_id}", response_model=MatterResponse)
def read_matter(s: Service, matter_id: Identifier) -> dict[str, Any]:
    return {"data": s.read(matter_id)}


@router.get("/{matter_id}/versions/{version}", response_model=MatterResponse)
def matter_version(
    s: Service, matter_id: Identifier, version: int = Path(ge=1, le=2147483647)
) -> dict[str, Any]:
    return {"data": s.read(matter_id, version)}


@router.post("", response_model=MatterResponse)
def create_matter(s: Service, body: Create) -> dict[str, Any]:
    return {"data": s.write("create", None, body)}


@router.put("/{matter_id}", response_model=MatterResponse)
def revise_matter(s: Service, matter_id: Identifier, body: Edit) -> dict[str, Any]:
    return {"data": s.write("edit", matter_id, body)}


@router.post("/{matter_id}/submit", response_model=MatterResponse)
def submit_matter(s: Service, matter_id: Identifier, body: Submit) -> dict[str, Any]:
    return {"data": s.write("submit", matter_id, body)}


@router.post("/{matter_id}/withdraw", response_model=MatterResponse)
def withdraw_matter(s: Service, matter_id: Identifier, body: Change) -> dict[str, Any]:
    return {"data": s.write("withdraw", matter_id, body)}


@router.post("/{matter_id}/decide", response_model=MatterResponse)
def decide_matter(s: Service, matter_id: Identifier, body: Decide) -> dict[str, Any]:
    return {"data": s.write("decide", matter_id, body)}
