"""HTTP 适配：只做认证/参数/错误映射，事务由 core.db 统一结束。"""

from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.workspace.domain import WorkspaceError
from app.modules.task_execution.domain import ExecutionError
from .application import Candidates
from .domain import CandidateError
from .public import service
from .schemas import Decision, ModelConfirmation, MeetingMemoryConfirmation
from .meeting import MeetingCandidates
from .managed import ManagedExtraction

router = APIRouter(tags=["memory-candidates"])


def meeting_dependency(
    actor: Principal = Depends(principal), session: Session = Depends(db)
) -> MeetingCandidates:
    return MeetingCandidates(session, actor)


MeetingService = Annotated[MeetingCandidates, Depends(meeting_dependency)]


def meeting_call(response: Response, action: Any, *args: Any) -> Any:
    """候选状态与权限拒绝均不可缓存，尤其是未知写入后的原版本 404 查询。

    FastAPI 异常响应会替换注入的 Response，因此业务拒绝也显式带相同头，
    避免中间缓存把“尚未创建”保留到创建成功之后。DTO 校验仍由框架处理。
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        return call(action, *args)
    except HTTPException as error:
        error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
        raise


@router.post("/meetings/{resource_id}/memory-candidates", operation_id="requestMeetingMemoryCandidates")
def request_meeting_memory(
    resource_id: str, body: MeetingMemoryConfirmation, service: MeetingService, response: Response
) -> Any:
    return meeting_call(response, service.request, resource_id, body.version, body.confirmed)


@router.get("/meetings/{resource_id}/memory-candidates", operation_id="getMeetingMemoryCandidates")
def get_meeting_memory(
    resource_id: str, service: MeetingService, response: Response, version: int = Query(ge=1)
) -> Any:
    return meeting_call(response, service.read, resource_id, version)


def dependency(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Candidates:
    return service(session, actor)


Service = Annotated[Candidates, Depends(dependency)]


def call(action: Any, *args: Any) -> Any:
    try:
        return {"data": action(*args)}
    except (CandidateError, WorkspaceError) as error:
        raise HTTPException(error.status, {"code": error.code, "message": error.message}) from error
    except ExecutionError as error:
        messages = {
            "memory_model_not_authorized": "模型提取尚未启用，请继续使用手工记忆或明确声明",
            "model_confirmation_required": "请先确认此条原文的模型提取授权",
            "version_conflict": "候选已变化，请刷新后重新核对",
            "model_evidence_invalid": "此条内容不满足提取范围，请改用手工记忆",
            "local_extraction_available": "此条可在本地处理，请刷新候选",
            "source_or_authorization_changed": "来源或授权已变化，请勿提交旧候选",
        }
        raise HTTPException(
            error.status,
            {"code": error.code, "message": messages.get(error.code, "提取任务状态已变化，请刷新后核对")},
        ) from None


@router.get("/memory-candidates", operation_id="listMemoryCandidates")
def read(service: Service, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)) -> Any:
    return call(service.read, page, page_size)


@router.post("/memory-candidates/{candidate_id}/confirm", operation_id="confirmMemoryCandidate")
def confirm(candidate_id: str, body: Decision, service: Service) -> Any:
    return call(service.decide, candidate_id, body.version, True)


@router.post("/memory-candidates/{candidate_id}/reject", operation_id="rejectMemoryCandidate")
def reject(candidate_id: str, body: Decision, service: Service) -> Any:
    return call(service.decide, candidate_id, body.version, False)


def model_dependency(
    actor: Principal = Depends(principal), session: Session = Depends(db)
) -> ManagedExtraction:
    return ManagedExtraction(session, actor)


ModelService = Annotated[ManagedExtraction, Depends(model_dependency)]


@router.post("/memory-candidates/{candidate_id}/extract-model", operation_id="requestModelMemoryExtraction")
def extract_model(candidate_id: str, body: ModelConfirmation, service: ModelService) -> Any:
    return call(service.request_model, candidate_id, body.version, body.confirmed)


@router.get("/memory-candidates/{candidate_id}/model-extraction", operation_id="getModelMemoryExtraction")
def model_extraction(candidate_id: str, service: ModelService) -> Any:
    return call(service.read, candidate_id)


@router.post(
    "/memory-candidates/{candidate_id}/model-extraction/cancel", operation_id="cancelModelMemoryExtraction"
)
def cancel_model_extraction(candidate_id: str, body: Decision, service: ModelService) -> Any:
    return call(service.cancel, candidate_id, body.version)


@router.get(
    "/memory-candidates/{candidate_id}/model-extraction/usage", operation_id="getModelMemoryExtractionUsage"
)
def model_extraction_usage(candidate_id: str, service: ModelService) -> Any:
    return call(service.usage, candidate_id)
