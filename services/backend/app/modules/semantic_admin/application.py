"""平台语义配置用例；调用方持有请求事务，失败整体回滚，不调用提供方。

保存采用版本条件 UPDATE；创建的唯一键冲突在保存点内转换为版本冲突，
避免并发管理员最后写入覆盖。只有部署名单可进入平台 RLS 作用域；企业
管理员身份不授予此权限。公开返回值全部正向枚举，密钥/密文不进入 DTO。
"""

from typing import Any, cast
from sqlalchemy.engine import CursorResult

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.model_admin.config import operator_ids, validate_base_url
from app.modules.model_admin.public import platform_scope
from app.modules.model_admin.vault import VaultUnavailable, cipher, seal
from app.modules.task_execution.domain import ExecutionError

from .models import SemanticConfig, utcnow
from .schemas import ConfigurationInput, PURPOSES


def require_operator(actor_id: str) -> None:
    if actor_id not in operator_ids():
        raise ExecutionError("PLATFORM_ADMIN_REQUIRED", 403)


def require_purpose(purpose: str) -> None:
    if purpose not in PURPOSES:
        raise ExecutionError("SEMANTIC_PURPOSE_UNSUPPORTED", 422)


def storage_ready() -> bool:
    """仅核对本地成熟密钥库可用性，不解密现有凭据或触发远端探测。"""
    try:
        cipher()
        return True
    except VaultUnavailable:
        return False


def configuration_data(values: ConfigurationInput) -> dict[str, Any]:
    return values.model_dump(exclude={"version", "enabled", "api_key", "clear_key"})


def dto(purpose: str, row: SemanticConfig | None) -> dict[str, Any]:
    """未创建项返回 version=0，不能自动选聊天配置或其它用途的凭据。"""
    return {
        "purpose": purpose,
        "version": row.version if row else 0,
        "configuration": dict(row.data) if row else None,
        "enabled": bool(row and row.enabled),
        "has_api_key": bool(row and row.encrypted_key),
        "storage_ready": storage_ready(),
        "updated_at": row.updated_at.isoformat() if row else None,
    }


def read(session: Session, actor_id: str, purpose: str) -> dict[str, Any]:
    require_operator(actor_id)
    require_purpose(purpose)
    with platform_scope(session):
        row = session.scalar(
            select(SemanticConfig)
            .where(SemanticConfig.purpose == purpose)
            .execution_options(populate_existing=True)
        )
        return dto(purpose, row)


def save(session: Session, actor_id: str, purpose: str, values: ConfigurationInput) -> dict[str, Any]:
    """空 Key 保留；更换接收端或协议必须重输/清除，避免旧凭据流向新目标。

    先验证和密封再写入，不修改其它用途，不自动启用业务总开关。CAS 使同
    版本重放明确冲突，事务边界由调用方统一提交；没有自动重试或后台外发。
    """
    require_operator(actor_id)
    require_purpose(purpose)
    expected_protocol = "openai_embeddings" if purpose == "memory_embedding" else "generic_rerank_v1"
    if values.protocol != expected_protocol:
        raise ExecutionError("SEMANTIC_PROTOCOL_MISMATCH", 422)
    try:
        base = validate_base_url(values.base_url)
    except ValueError:
        raise ExecutionError("SEMANTIC_ENDPOINT_NOT_ALLOWED", 422) from None
    with platform_scope(session):
        row = session.scalar(
            select(SemanticConfig)
            .where(SemanticConfig.purpose == purpose)
            .execution_options(populate_existing=True)
        )
        if (row.version if row else 0) != values.version:
            raise ExecutionError("SEMANTIC_VERSION_CONFLICT", 409)
        secret = values.api_key.get_secret_value() if values.api_key else ""
        encrypted = row.encrypted_key if row else None
        if (
            encrypted
            and not secret
            and not values.clear_key
            and row is not None
            and (row.data.get("base_url"), row.data.get("protocol")) != (base, values.protocol)
        ):
            raise ExecutionError("SEMANTIC_KEY_REENTRY_REQUIRED", 422)
        if secret:
            try:
                encrypted = seal(secret)
            except VaultUnavailable:
                raise ExecutionError("SEMANTIC_VAULT_UNAVAILABLE", 503) from None
        elif values.clear_key:
            encrypted = None
        if values.enabled and not encrypted:
            raise ExecutionError("SEMANTIC_KEY_REQUIRED", 422)
        data = configuration_data(values) | {"base_url": base}
        columns = {
            "version": values.version + 1,
            "data": data,
            "enabled": values.enabled,
            "encrypted_key": encrypted,
            "updated_at": utcnow(),
        }
        if row is None:
            try:
                with session.begin_nested():
                    session.add(SemanticConfig(purpose=purpose, **columns))
                    session.flush()
            except IntegrityError:
                raise ExecutionError("SEMANTIC_VERSION_CONFLICT", 409) from None
        else:
            result = session.execute(
                update(SemanticConfig)
                .where(SemanticConfig.purpose == purpose, SemanticConfig.version == values.version)
                .values(**columns)
                .execution_options(synchronize_session=False)
            )
            if cast(CursorResult[Any], result).rowcount != 1:
                raise ExecutionError("SEMANTIC_VERSION_CONFLICT", 409)
        return read(session, actor_id, purpose)
