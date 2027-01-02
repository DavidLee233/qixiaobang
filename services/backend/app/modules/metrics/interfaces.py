"""指标 HTTP 端口。成功投影白名单，异常继续抛出以使请求事务回滚。"""

from collections.abc import Generator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.core import Principal, db, principal
from app.modules.matters.domain import MatterError
from app.modules.workspace.domain import WorkspaceError
from .application import Metrics
from .infrastructure import MetricError, Repository
from . import schemas as dto

router = APIRouter(prefix="/metrics", tags=["business-metrics"])


def service(
    response: Response, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Generator[Metrics, None, None]:
    """不缓存经营数据。工作区失效和事项冲突沿用原错误码，调用方应刷新后重新确认。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        yield Metrics(Repository(session, actor))
    except (MetricError, WorkspaceError, MatterError) as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc


Service = Annotated[Metrics, Depends(service)]


@router.get("", response_model=dto.PageResponse)
def list_metrics(
    s: Service,
    page: int = Query(1, ge=1, le=1000000),
    page_size: int = Query(20, ge=1, le=100),
    risk: dto.Risk | None = None,
) -> dict[str, Any]:
    return {"data": s.listing(page, page_size, risk)}


@router.get("/{metric_id}", response_model=dto.DetailResponse)
def get_metric(metric_id: dto.Identifier, s: Service) -> dict[str, Any]:
    return {"data": s.read(metric_id)}


@router.post("", response_model=dto.DetailResponse)
def create_metric(body: dto.Create, s: Service) -> dict[str, Any]:
    return {"data": s.save(None, body)}


@router.post("/{metric_id}", response_model=dto.DetailResponse)
def update_metric(metric_id: dto.Identifier, body: dto.Update, s: Service) -> dict[str, Any]:
    return {"data": s.save(metric_id, body)}


@router.post("/{metric_id}/observations", response_model=dto.DetailResponse)
def record_observation(metric_id: dto.Identifier, body: dto.Observation, s: Service) -> dict[str, Any]:
    """沿用企业管理员认证，不另开匿名回调；同版、同口径才允许自动回填。"""
    return {"data": s.observe(metric_id, body)}


@router.post("/{metric_id}/analysis", response_model=dto.AnalysisResponse)
def analyze_metric(metric_id: dto.Identifier, body: dto.Analysis, s: Service) -> dict[str, Any]:
    return {"data": s.preview(metric_id, body)}


@router.post("/{metric_id}/matter", response_model=dto.LinkResponse)
def generate_metric_matter(metric_id: dto.Identifier, body: dto.Generate, s: Service) -> dict[str, Any]:
    return {"data": s.generate(metric_id, body)}
