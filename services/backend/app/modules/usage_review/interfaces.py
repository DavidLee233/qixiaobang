"""平台运营入口只装配应用用例；错误必须抛出以回滚整个结案事务。

读取不包含正文、Key 或任务快照。写操作必须显式提供依据、原因、期望版本和
幂等键；权限来自部署运营名单，企业 admin 身份本身不授予核对能力。
"""

from typing import Annotated, Any, cast
from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.chat.interfaces import call
from .application import UsageReview
from .schemas import ResolutionInput

router = APIRouter(tags=["platform-usage-review"])


def service(actor: Principal = Depends(principal), session: Session = Depends(db)) -> UsageReview:
    return cast(UsageReview, call(UsageReview, session, actor))


Service = Annotated[UsageReview, Depends(service)]


@router.get("/admin/chat-usage", operation_id="listChatUsageReviews")
def pending(service: Service, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)) -> Any:
    return {"data": call(service.pending, offset, limit)}


@router.get("/admin/chat-usage/resolutions", operation_id="listChatUsageResolutions")
def history(service: Service, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)) -> Any:
    return {"data": call(service.history, offset, limit)}


@router.get("/admin/chat-usage/{run_id}", operation_id="getChatUsageReview")
def details(run_id: str, service: Service) -> Any:
    return {"data": call(service.details, run_id)}


@router.post("/admin/chat-usage/{run_id}/resolve", operation_id="resolveChatUsageReview")
def resolve(
    run_id: str,
    values: ResolutionInput,
    service: Service,
    key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")
    ],
) -> Any:
    return {"data": call(service.resolve, run_id, key, values)}
