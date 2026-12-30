"""平台接入用例：显式权限上下文、版本冲突、密文存储与可审计测试意图。

本模块采用ADR11同类有界事务脚本，只访问本模块ORM。调用者统一提交，
所有变更先锁定单例control，避免默认配置和并发删除/Key轮换不一致。
外部API不在此事务中调用；诊断由持久化队列状态供受控Worker领取。
"""

from typing import Any
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from fastapi import HTTPException
from app.modules.model_admin.catalog import presets
from app.modules.model_admin.config import live_enabled, validate_base_url
from app.modules.model_admin.models import (
    ModelAudit,
    ModelControl,
    ModelDiagnostic,
    ModelProfile,
    ModelTaskRoute,
    utcnow,
)
from app.modules.model_admin.schemas import DiagnosticInput, ProfileInput, RoutingInput
from app.modules.model_admin.vault import VaultUnavailable, cipher, seal


def fail(status: int, code: str, message: str) -> None:
    raise HTTPException(status, {"code": code, "message": message})


def storage_ready() -> bool:
    try:
        cipher()
        return True
    except VaultUnavailable:
        return False


def profile_dto(profile: ModelProfile) -> dict[str, Any]:
    """正向白名单：密文和Key尾号都不返回，只显示是否已配置。"""
    return {
        key: getattr(profile, key)
        for key in (
            "id",
            "version",
            "name",
            "vendor",
            "protocol",
            "base_url",
            "model_id",
            "enabled",
            "output_limit_field",
            "configured_tpm",
            "configured_rpm",
            "timeout_seconds",
        )
    } | {"has_api_key": bool(profile.encrypted_key), "updated_at": profile.updated_at.isoformat()}


def diagnostic_dto(item: ModelDiagnostic) -> dict[str, Any]:
    return {
        "id": item.id,
        "profile_id": item.profile_id,
        "profile_version": item.profile_version,
        "mode": item.mode,
        "state": item.state,
        "result": item.result,
        "created_at": item.created_at.isoformat(),
        "updated_at": item.updated_at.isoformat(),
    }


def control(session: Session, lock: bool = False) -> ModelControl:
    query = select(ModelControl).where(ModelControl.id == "main")
    item = session.scalar(query.with_for_update() if lock else query)
    if item is None:
        fail(503, "MODEL_CONTROL_UNAVAILABLE", "模型管理尚未完成部署")
    assert item is not None
    return item


def load_profile(session: Session, profile_id: str) -> ModelProfile:
    item = session.get(ModelProfile, profile_id)
    if item is None or item.deleted:
        fail(404, "MODEL_PROFILE_NOT_FOUND", "配置不存在")
    assert item is not None
    return item


def expect(actual: int, expected: int) -> None:
    if actual != expected:
        fail(409, "MODEL_VERSION_CONFLICT", "配置已变更，请刷新后重新确认")


def audit(session: Session, actor_id: str, action: str, target_id: str) -> None:
    """审计只记录谁对哪个资源做何操作，不写输入参数或API Key。"""
    session.add(ModelAudit(actor_id=actor_id, action=action, target_id=target_id))


def list_profiles(session: Session) -> dict[str, Any]:
    routing = control(session)
    return {
        "items": [
            profile_dto(row)
            for row in session.scalars(
                select(ModelProfile)
                .where(ModelProfile.deleted.is_(False))
                .order_by(ModelProfile.name, ModelProfile.id)
            ).all()
        ],
        "routing": {"version": routing.version, "default_profile_id": routing.default_profile_id},
        "live_tests_enabled": live_enabled(),
        "storage_ready": storage_ready(),
    }


def save_profile(
    session: Session,
    actor_id: str,
    values: ProfileInput,
    profile_id: str | None = None,
    version: int | None = None,
) -> dict[str, Any]:
    routing = control(session, lock=True)
    if profile_id is None:
        count = (
            session.scalar(
                select(func.count()).select_from(ModelProfile).where(ModelProfile.deleted.is_(False))
            )
            or 0
        )
        if count >= 100:
            fail(409, "MODEL_CONFIG_LIMIT", "配置数量已达100条，请先清理停用配置")
        profile = ModelProfile()
        session.add(profile)
    else:
        profile = load_profile(session, profile_id)
        expect(profile.version, version or 0)
        route_in_use = session.scalar(
            select(ModelTaskRoute.purpose).where(ModelTaskRoute.profile_id == profile_id).limit(1)
        )
        if (routing.default_profile_id == profile_id or route_in_use) and (
            not values.enabled or values.clear_key
        ):
            fail(409, "MODEL_DEFAULT_IN_USE", "请先更换或取消默认模型")
        profile.version += 1
    try:
        base = validate_base_url(values.base_url)
    except ValueError:
        fail(422, "MODEL_ENDPOINT_NOT_ALLOWED", "请使用部署允许名单中的可信HTTPS Base URL")
        raise AssertionError("unreachable")
    preset = next(item for item in presets() if item["vendor"] == values.vendor)
    if values.protocol not in preset["protocols"]:
        fail(422, "MODEL_PROTOCOL_MISMATCH", "该厂商预设不支持此协议，请核对官方文档")
    secret = values.api_key.get_secret_value() if values.api_key else ""
    if (
        profile_id is not None
        and profile.encrypted_key
        and not secret
        and not values.clear_key
        and (profile.base_url, profile.vendor, profile.protocol) != (base, values.vendor, values.protocol)
    ):
        # 修改接收凭据的目标或其鉴权协议时，旧Key不能被无意转发到新服务。
        fail(422, "MODEL_KEY_REENTRY_REQUIRED", "更改厂商、协议或接入地址时，请重新输入对应密钥或清除旧密钥")
    if secret:
        try:
            profile.encrypted_key = seal(secret)
        except VaultUnavailable:
            fail(503, "MODEL_VAULT_UNAVAILABLE", "服务端密钥存储未就绪，请联系部署管理员")
    elif values.clear_key:
        profile.encrypted_key = None
    for key, value in values.model_dump(exclude={"api_key", "clear_key", "version", "base_url"}).items():
        setattr(profile, key, value)
    profile.base_url = base
    profile.updated_at = utcnow()
    session.flush()
    audit(session, actor_id, "profile_update" if profile_id else "profile_create", profile.id)
    return profile_dto(profile)


def delete_profile(session: Session, actor_id: str, profile_id: str, version: int) -> dict[str, bool]:
    routing = control(session, lock=True)
    profile = load_profile(session, profile_id)
    expect(profile.version, version)
    route_in_use = session.scalar(
        select(ModelTaskRoute.purpose).where(ModelTaskRoute.profile_id == profile_id).limit(1)
    )
    if routing.default_profile_id == profile_id or route_in_use:
        fail(409, "MODEL_DEFAULT_IN_USE", "请先更换或取消默认模型")
    profile.deleted, profile.enabled, profile.encrypted_key = True, False, None
    profile.version += 1
    profile.updated_at = utcnow()
    audit(session, actor_id, "profile_delete_key_erased", profile_id)
    return {"deleted": True}


def set_routing(session: Session, actor_id: str, values: RoutingInput) -> dict[str, Any]:
    item = control(session, lock=True)
    expect(item.version, values.version)
    if values.default_profile_id is not None:
        target = load_profile(session, values.default_profile_id)
        if not target.enabled or not target.encrypted_key:
            fail(409, "MODEL_NOT_READY", "请选择已启用且配置Key的模型")
    item.default_profile_id = values.default_profile_id
    item.version += 1
    audit(session, actor_id, "routing_update", values.default_profile_id or "none")
    return {"version": item.version, "default_profile_id": item.default_profile_id}


def create_diagnostic(
    session: Session, actor_id: str, profile_id: str, request_key: str, values: DiagnosticInput
) -> dict[str, Any]:
    """一次意图一个唯一键；重放返回原结果，不重复收费。绝不自动重试外部请求。"""
    control(session, lock=True)
    existing = session.scalar(
        select(ModelDiagnostic).where(
            ModelDiagnostic.actor_id == actor_id, ModelDiagnostic.request_key == request_key
        )
    )
    if existing is not None:
        if (existing.profile_id, existing.profile_version, existing.mode) != (
            profile_id,
            values.version,
            values.mode,
        ):
            fail(409, "MODEL_IDEMPOTENCY_CONFLICT", "同一请求编号不能用于不同测试")
        return diagnostic_dto(existing)
    profile = load_profile(session, profile_id)
    expect(profile.version, values.version)
    if not values.confirm_external:
        fail(422, "MODEL_TEST_CONFIRMATION_REQUIRED", "请确认测试会发送合成内容到所选厂商并可能产生API费用")
    pending = (
        session.scalar(
            select(func.count())
            .select_from(ModelDiagnostic)
            .where(ModelDiagnostic.state.in_(["queued", "running"]))
        )
        or 0
    )
    if pending >= 10:
        fail(429, "MODEL_DIAGNOSTIC_BUSY", "已有较多测试等待处理，请稍后重试")
    reason = (
        "live_tests_disabled"
        if not live_enabled()
        else "profile_disabled"
        if not profile.enabled
        else "missing_key"
        if not profile.encrypted_key
        else "vault_unavailable"
        if not storage_ready()
        else None
    )
    item = ModelDiagnostic(
        profile_id=profile_id,
        profile_version=profile.version,
        actor_id=actor_id,
        request_key=request_key,
        mode=values.mode,
        state="blocked" if reason else "queued",
        result={"error_code": reason} if reason else {},
    )
    session.add(item)
    session.flush()
    audit(session, actor_id, "diagnostic_create", item.id)
    return diagnostic_dto(item)


def list_diagnostics(session: Session, profile_id: str | None, offset: int, limit: int) -> dict[str, Any]:
    query = select(ModelDiagnostic)
    if profile_id:
        query = query.where(ModelDiagnostic.profile_id == profile_id)
    count = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = session.scalars(
        query.order_by(ModelDiagnostic.created_at.desc(), ModelDiagnostic.id).offset(offset).limit(limit)
    )
    return {"items": [diagnostic_dto(item) for item in items], "total": count}
