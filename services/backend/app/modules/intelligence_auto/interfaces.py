"""自动情报HTTP组合根：认证、DTO和安全错误转换；无网络或调度副作用。"""

from typing import Annotated, Any, Callable
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from .domain import AutoError
from .public import Automation
from .runtime import effective, load_config
from .schemas import SettingsInput

_MESSAGES = {
    "version_conflict": "配置已变化，请刷新后重新确认保存",
    "confirmation_required": "请先确认关键词可公开检索并授权周期执行",
    "unsafe_public_query": "关键词包含疑似地址、联系方式或凭据，请改为公开行业关键词",
    "invalid_public_queries": "请填写1至3条公开关键词，每条不超过160字",
    "duplicate_public_query": "公开关键词不能重复",
    "invalid_interval": "扫描间隔须为1至168小时",
    "intelligence_disabled": "请先开启情报总开关并启用至少一个关注方向",
    "identity_inactive": "当前身份无法启用自动情报",
    "consent_withdrawn": "请先重新确认隐私同意",
    "account_deleting": "账号正在注销",
}


class AutoRoute(APIRoute):
    def get_route_handler(self) -> Callable[..., Any]:
        original = super().get_route_handler()

        async def handle(request: Any) -> Any:
            try:
                return await original(request)
            except AutoError as exc:
                raise HTTPException(
                    exc.status,
                    {
                        "code": exc.code,
                        "message": _MESSAGES.get(exc.code, "自动情报状态已变化，请刷新后重试"),
                    },
                ) from exc

        return handle


router = APIRouter(tags=["intelligence-automation"], route_class=AutoRoute)


def service(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Automation:
    return Automation(session, actor)


Service = Annotated[Automation, Depends(service)]
Actor = Annotated[Principal, Depends(principal)]


@router.get("/intelligence/automation", operation_id="getIntelligenceAutomation")
def settings(auto: Service, actor: Actor, session: Session = Depends(db)) -> Any:
    return {"data": auto.store.schedule().view(effective(session, load_config(actor.tenant_id)).ready)}


@router.put("/intelligence/automation", operation_id="putIntelligenceAutomation")
def save(body: SettingsInput, auto: Service, actor: Actor, session: Session = Depends(db)) -> Any:
    result = auto.configure(**body.model_dump())
    return {"data": result.view(effective(session, load_config(actor.tenant_id)).ready)}


@router.get("/intelligence/automation/runs", operation_id="listIntelligenceAutomationRuns")
def history(
    auto: Service, page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100)
) -> Any:
    return {"data": auto.list_runs(page, page_size)}
