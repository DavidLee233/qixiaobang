"""经营工作台 HTTP 边界：只允许预定义栏目，响应模型剔除业务域内部字段。"""

from collections.abc import Generator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.core import Principal, db, principal
from app.modules.metrics.infrastructure import MetricError
from app.modules.task_execution.public import ExecutionError
from app.modules.workspace.domain import WorkspaceError
from .application import Dashboard
from .schemas import DashboardPageResponse, DashboardResponse, Section

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


def service(
    response: Response, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Generator[Dashboard, None, None]:
    """禁止共享终端缓存摘要。领域异常必须向外抛，不能将无权限或执行异常降级为成功。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        yield Dashboard(session, actor)
    except (MetricError, WorkspaceError) as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc
    except ExecutionError as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": "请刷新后重新查看情报"}) from exc


Service = Annotated[Dashboard, Depends(service)]


@router.get("", response_model=DashboardResponse)
def get_dashboard(s: Service) -> dict[str, Any]:
    return {"data": s.overview()}


@router.get("/{section}", response_model=DashboardPageResponse)
def get_dashboard_section(
    section: Section,
    s: Service,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(5, ge=1, le=20),
) -> dict[str, Any]:
    return {"data": s.section(section, page, page_size)}
