"""组合根：只装配路由、统一异常及可观测请求编号，不实现领域规则。"""

import uuid
import logging
from collections.abc import Callable, Awaitable
from starlette.responses import Response
from fastapi import FastAPI, Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from app.core import engine
from app.identity import router as identity_router
from app.modules.identity.contact_interfaces import router as account_security_router

app = FastAPI(title="企小帮业务底座", version="0.3.0")
app.include_router(identity_router, prefix="/api/v1")
app.include_router(account_security_router, prefix="/api/v1")


@app.middleware("http")
async def request_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    request.state.request_id = str(uuid.uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


def error(request: Request, status: int, message: str) -> JSONResponse:
    return JSONResponse(
        {
            "error": {"code": f"HTTP_{status}", "message": message},
            "request_id": getattr(request.state, "request_id", ""),
        },
        status_code=status,
        headers={"X-Request-ID": getattr(request.state, "request_id", "")},
    )


@app.exception_handler(HTTPException)
async def business_error(request: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict):
        return JSONResponse(
            {
                "error": {
                    "code": exc.detail.get("code", f"HTTP_{exc.status_code}"),
                    "message": exc.detail.get("message", "操作未完成，请检查状态"),
                },
                "request_id": getattr(request.state, "request_id", ""),
            },
            status_code=exc.status_code,
        )
    return error(request, exc.status_code, str(exc.detail))


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error(request, 422, "参数不符合接口要求")


@app.exception_handler(IntegrityError)
async def conflict(request: Request, exc: IntegrityError) -> JSONResponse:
    return error(request, 409, "请求冲突，请刷新后重试")


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """未知失败保留可定位编号，不向客户端或应用日志泄露SQL参数/企业正文。

    事务仍由db依赖异常退出时回滚。本处理器只收口传输；不把失败转换为成功，
    不重试可能已经生效的写操作。日志仅含编号和异常类型，详细诊断需受控复现。
    """
    logging.getLogger(__name__).error(
        "request_failed request_id=%s error_type=%s",
        getattr(request.state, "request_id", ""),
        type(exc).__name__,
    )
    return error(request, 500, "服务暂时不可用，请保留请求编号后重试")


@app.get("/health")
def health() -> dict[str, str]:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok", "version": app.version}


def register_modules() -> None:
    from app.modules.actions.interfaces import router as actions
    from app.modules.reviews.interfaces import router as reviews
    from app.modules.lessons.interfaces import router as lessons
    from app.modules.summaries.interfaces import router as summaries
    from app.modules.metrics.interfaces import router as metrics
    from app.modules.dashboard.interfaces import router as dashboard
    from app.modules.matters.interfaces import router as matters
    from app.modules.notification_delivery.interfaces import router as notification_delivery
    from app.modules.chat.interfaces import router as chat
    from app.modules.chat.stream_interfaces import router as chat_stream
    from app.modules.releases.interfaces import router as releases
    from app.modules.model_admin.interfaces import router as model_admin
    from app.modules.workspace.interfaces import router as workspace
    from app.modules.commerce.interfaces import router as commerce
    from app.modules.knowledge.interfaces import router as knowledge
    from app.modules.usage_review.interfaces import router as usage_review
    from app.modules.memory_candidates.interfaces import router as memory_candidates
    from app.modules.document_preview.interfaces import router as document_preview
    from app.modules.capability_admin.interfaces import router as capability_admin
    from app.modules.task_usage.interfaces import router as task_usage
    from app.modules.intelligence_auto.interfaces import router as intelligence_auto
    from app.modules.semantic_admin.interfaces import router as semantic_admin
    from app.modules.evidence_admin.interfaces import router as evidence_admin
    from app.modules.semantic_memory import models as _semantic_models  # noqa: F401

    # 静态/devices能力路径先于工作区旧的 /notifications/{resource_id}。
    app.include_router(notification_delivery, prefix="/api/v1")
    app.include_router(workspace, prefix="/api/v1")
    app.include_router(commerce, prefix="/api/v1")
    app.include_router(releases, prefix="/api/v1")
    app.include_router(model_admin, prefix="/api/v1")
    app.include_router(chat, prefix="/api/v1")
    app.include_router(chat_stream, prefix="/api/v1")
    app.include_router(knowledge, prefix="/api/v1")
    app.include_router(usage_review, prefix="/api/v1")
    app.include_router(memory_candidates, prefix="/api/v1")
    app.include_router(document_preview, prefix="/api/v1")
    app.include_router(capability_admin, prefix="/api/v1")
    app.include_router(task_usage, prefix="/api/v1")
    app.include_router(intelligence_auto, prefix="/api/v1")
    app.include_router(semantic_admin, prefix="/api/v1")
    app.include_router(evidence_admin, prefix="/api/v1")
    app.include_router(matters, prefix="/api/v1")
    app.include_router(actions, prefix="/api/v1")
    app.include_router(reviews, prefix="/api/v1")
    app.include_router(lessons, prefix="/api/v1")
    app.include_router(summaries, prefix="/api/v1")
    app.include_router(metrics, prefix="/api/v1")
    app.include_router(dashboard, prefix="/api/v1")


register_modules()
