"""平台管理HTTP入口；企业角色与平台运营权限完全分开。

认证仍由identity验证会话，名单仅从受控部署配置加载。只有成功验证后设置
事务局部RLS标记，连接池归还后不会残留；请求参数不能指定此身份。
"""

from typing import Annotated, Any
from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.model_admin import application as usecases
from app.modules.model_admin.catalog import presets
from app.modules.model_admin.config import operator_ids
from app.modules.model_admin.schemas import (
    DiagnosticInput,
    ProfileInput,
    ProfileUpdate,
    RoutingInput,
    VersionInput,
    TaskPurpose,
    TaskRoutingInput,
)

router = APIRouter(tags=["platform-model-admin"])


def operator(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Principal:
    if actor.user_id not in operator_ids():
        usecases.fail(403, "PLATFORM_ADMIN_REQUIRED", "仅平台运营管理员可管理模型接入")
    session.execute(text("SELECT set_config('qxb.platform_admin','true',true)"))
    return actor


@router.get("/admin/models/task-routing")
def task_routes(actor: Principal = Depends(operator), session: Session = Depends(db)) -> dict[str, Any]:
    from .routing import routes

    return {"data": routes(session)}


@router.put("/admin/models/task-routing/{purpose}")
def put_task_route(
    purpose: TaskPurpose,
    values: TaskRoutingInput,
    actor: Principal = Depends(operator),
    session: Session = Depends(db),
) -> dict[str, Any]:
    from .routing import set_route

    return {"data": set_route(session, actor.user_id, purpose, values)}


@router.get("/admin/model-access")
def access(actor: Principal = Depends(principal)) -> dict[str, Any]:
    return {"data": {"is_platform_admin": actor.user_id in operator_ids()}}


@router.get("/admin/models/catalog")
def catalog(actor: Principal = Depends(operator)) -> dict[str, Any]:
    return {"data": {"presets": presets()}}


@router.get("/admin/models")
def profiles(actor: Principal = Depends(operator), session: Session = Depends(db)) -> dict[str, Any]:
    return {"data": usecases.list_profiles(session)}


@router.post("/admin/models", status_code=201)
def create(
    values: ProfileInput, actor: Principal = Depends(operator), session: Session = Depends(db)
) -> dict[str, Any]:
    return {"data": usecases.save_profile(session, actor.user_id, values)}


@router.put("/admin/models/routing")
def routing(
    values: RoutingInput, actor: Principal = Depends(operator), session: Session = Depends(db)
) -> dict[str, Any]:
    return {"data": usecases.set_routing(session, actor.user_id, values)}


@router.get("/admin/models/diagnostics")
def history(
    profile_id: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    actor: Principal = Depends(operator),
    session: Session = Depends(db),
) -> dict[str, Any]:
    return {"data": usecases.list_diagnostics(session, profile_id, offset, limit)}


@router.put("/admin/models/{profile_id}")
def update(
    profile_id: str,
    values: ProfileUpdate,
    actor: Principal = Depends(operator),
    session: Session = Depends(db),
) -> dict[str, Any]:
    return {"data": usecases.save_profile(session, actor.user_id, values, profile_id, values.version)}


@router.post("/admin/models/{profile_id}/delete")
def delete(
    profile_id: str,
    values: VersionInput,
    actor: Principal = Depends(operator),
    session: Session = Depends(db),
) -> dict[str, Any]:
    return {"data": usecases.delete_profile(session, actor.user_id, profile_id, values.version)}


@router.post("/admin/models/{profile_id}/diagnostics", status_code=202)
def diagnose(
    profile_id: str,
    values: DiagnosticInput,
    request_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")
    ],
    actor: Principal = Depends(operator),
    session: Session = Depends(db),
) -> dict[str, Any]:
    return {"data": usecases.create_diagnostic(session, actor.user_id, profile_id, request_key, values)}
