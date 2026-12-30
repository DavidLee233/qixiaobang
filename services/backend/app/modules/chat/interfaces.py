"""可靠对话HTTP组合根：仅做鉴权、DTO、用例装配与安全错误转换。

请求使用core.db同一事务；应用异常必须传播出依赖以回滚。读取和事件轮询不
排队、不生成新任务；写接口继续受全局撤回守卫和用例内作用域锁双重保护。
"""

from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core import Principal, db, principal
from app.modules.workspace.public import ChatAccess
from app.modules.workspace.domain import WorkspaceError
from .application import Chat
from .domain import ChatError
from .infrastructure import Repository
from .execution import ExecutionRepository
from .schemas import (
    CreateRun,
    EventsEnvelope,
    RunEnvelope,
    RunsEnvelope,
    SourceSettingsEnvelope,
    UsageEnvelope,
    public_run,
)
from .source_config import source_config

router = APIRouter(tags=["chat-runs"])


def service(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Chat:
    return Chat(Repository(session, actor), ChatAccess(session, actor), ExecutionRepository(session, actor))


Service = Annotated[Chat, Depends(service)]


def call(action: Any, *args: Any) -> Any:
    try:
        return action(*args)
    except (ChatError, WorkspaceError) as error:
        raise HTTPException(error.status, {"code": error.code, "message": error.message}) from error


@router.post(
    "/conversations/{conversation_id}/chat-runs",
    status_code=201,
    operation_id="createChatRun",
    response_model=RunEnvelope,
)
def create(conversation_id: str, body: CreateRun, chat: Service) -> Any:
    return {
        "data": public_run(
            call(
                chat.create,
                conversation_id,
                body.content,
                body.client_id,
                body.use_knowledge,
                body.skill_id,
                body.sources.model_dump(exclude_none=True) if body.sources else None,
                body.use_company_profile,
                body.use_memories,
                body.stream,
                body.semantic_memories,
            )
        )
    }


@router.get("/chat-capabilities", operation_id="getChatCapabilities")
def capabilities(actor: Principal = Depends(principal)) -> dict[str, Any]:
    import os
    from .policy import load_policy

    policy = load_policy()
    from app.modules.task_usage.policy import load_policy as task_policy

    tasks = task_policy()
    return {
        "data": {
            "semantic_memories": policy.enabled
            and actor.tenant_id in policy.allowed_tenants
            and tasks.enabled
            and actor.tenant_id in tasks.allowed_tenants
            and os.environ.get("QXB_MEMORY_SEMANTIC_ENABLED", "0") == "1",
            "stream": policy.enabled
            and actor.tenant_id in policy.allowed_tenants
            and os.environ.get("QXB_CHAT_STREAMING_ENABLED", "0") == "1",
        }
    }


@router.get(
    "/chat-sources/settings", operation_id="getChatSourceSettings", response_model=SourceSettingsEnvelope
)
def sources_settings(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Any:
    return {"data": source_config(actor.tenant_id, session).settings()}


@router.get(
    "/conversations/{conversation_id}/chat-runs", operation_id="listChatRuns", response_model=RunsEnvelope
)
def runs(
    conversation_id: str, chat: Service, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)
) -> Any:
    result = call(chat.list, conversation_id, page, page_size)
    result["items"] = [public_run(row) for row in result["items"]]
    return {"data": result}


@router.get("/chat-runs/{run_id}", operation_id="getChatRun", response_model=RunEnvelope)
def get(run_id: str, chat: Service) -> Any:
    return {"data": public_run(call(chat.get, run_id))}


@router.post("/chat-runs/{run_id}/cancel", operation_id="cancelChatRun", response_model=RunEnvelope)
def cancel(run_id: str, chat: Service) -> Any:
    return {"data": public_run(call(chat.cancel, run_id))}


@router.get("/chat-runs/{run_id}/events", operation_id="listChatRunEvents", response_model=EventsEnvelope)
def events(
    run_id: str, chat: Service, after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100)
) -> Any:
    return {"data": call(chat.events, run_id, after, limit)}


@router.get("/chat-runs/{run_id}/usage", operation_id="getChatRunUsage", response_model=UsageEnvelope)
def usage(run_id: str, chat: Service) -> Any:
    return {"data": call(chat.usage, run_id)}


@router.get("/chat-runs/{run_id}/memory-usage", operation_id="getChatMemoryUsage")
def memory_usage(
    run_id: str, chat: Service, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> Any:
    # 先查父问答权属，再返回最小计量事实，不能枚举别人的语义尝试ID。
    call(chat.get, run_id)
    from app.modules.semantic_memory.public import details

    return {"data": details(session, actor, run_id)}
