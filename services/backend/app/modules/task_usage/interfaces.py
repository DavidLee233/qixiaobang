"""本人计量和平台运营结案HTTP装配；错误抛出使数据库依赖整体回滚。"""

from typing import Annotated, Any, Callable
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.task_execution.domain import ExecutionError
from app.modules.workspace.public import TaskExecutionAccess, require_processing_allowed
from app.modules.task_execution.public import TaskExecution
from app.modules.workspace.domain import WorkspaceError
from .application import Accounting
from .review import Review
from .schemas import ResolutionInput

router = APIRouter(tags=["task-usage"])


def call(function: Callable[..., Any], *args: Any) -> Any:
    try:
        return function(*args)
    except ExecutionError as exc:
        raise HTTPException(
            exc.status, {"code": exc.code, "message": "用量记录已变化或不符合核对要求，请刷新后核对"}
        ) from None
    except WorkspaceError as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from None


def service(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Review:
    return call(Review, session, actor)  # type: ignore[no-any-return]


Service = Annotated[Review, Depends(service)]


@router.get("/tasks/{task_id}/usage", operation_id="getTaskUsage")
def usage(task_id: str, actor: Principal = Depends(principal), session: Session = Depends(db)) -> Any:
    # 先检查宿主权属；没有预留时返回空数组，不暴露他人的阶段ID。
    call(require_processing_allowed, session, actor)
    call(TaskExecution(session, actor, TaskExecutionAccess(session, actor)).get, task_id)
    return {"data": Accounting(session, actor).details(task_id)}


@router.get("/admin/task-usage", operation_id="listTaskUsageReviews")
def pending(service: Service, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)) -> Any:
    return {"data": call(service.pending, offset, limit)}


@router.get("/admin/task-usage/resolutions", operation_id="listTaskUsageResolutions")
def history(service: Service, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)) -> Any:
    return {"data": call(service.history, offset, limit)}


@router.get("/admin/task-usage/{charge_id}", operation_id="getTaskUsageReview")
def details(charge_id: str, service: Service) -> Any:
    return {"data": call(service.details, charge_id)}


@router.post("/admin/task-usage/{charge_id}/resolve", operation_id="resolveTaskUsageReview")
def resolve(
    charge_id: str,
    values: ResolutionInput,
    service: Service,
    key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")
    ],
) -> Any:
    return {"data": call(service.resolve, charge_id, key, values)}
