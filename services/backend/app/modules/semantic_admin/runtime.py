"""受信执行器配置门面；冻结路由、重新验证、瞬时解密与无 IO 客户端装配。

本模块不授予发送许可、不计费、不读取企业材料。上层必须先获得逐次授权
和原账本预算，并在提交许可、关闭事务后调用返回的提供方。独立部署开关
默认关闭；诊断开关 QXB_MODEL_LIVE_TESTS 永远不能启用本能力。
"""

from dataclasses import dataclass, field
import hashlib
import os
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.model_admin.config import allowed_hosts, validate_base_url
from app.modules.model_admin.public import platform_scope
from app.modules.model_admin.vault import VaultUnavailable, reveal
from app.modules.task_execution.domain import ExecutionError
from app.providers.adapters.semantic import (
    EmbeddingAdapterConfig,
    RerankAdapterConfig,
    build_embedding,
    build_rerank,
)
from app.providers.common import ProviderError
from app.providers.retrieval import EmbeddingProvider, RerankProvider

from .application import configuration_data
from .models import SemanticConfig
from .schemas import ConfigurationInput, PURPOSES


@dataclass(frozen=True, slots=True)
class Providers:
    """与上层运行时兼容的属性容器，避免将语义能力塞进聊天模型类型。"""

    embedding: EmbeddingProvider | None = field(default=None, repr=False)
    rerank: RerankProvider | None = field(default=None, repr=False)


def enabled() -> bool:
    return os.getenv("QXB_MEMORY_SEMANTIC_ENABLED", "0") == "1"


def _current(session: Session, stage: str) -> tuple[dict[str, Any], SemanticConfig] | None:
    if stage not in PURPOSES or not enabled():
        return None
    row = session.scalar(
        select(SemanticConfig)
        .where(SemanticConfig.purpose == stage)
        .execution_options(populate_existing=True)
    )
    if row is None or not row.enabled or not row.encrypted_key:
        return None
    try:
        # 持久 JSON 也重走严格 DTO，拒绝迁移错误/未知字段或不匹配协议。
        values = ConfigurationInput.model_validate(row.data | {"version": row.version})
        protocol = "openai_embeddings" if stage == "memory_embedding" else "generic_rerank_v1"
        if values.protocol != protocol or validate_base_url(values.base_url) != values.base_url:
            return None
    except (ValidationError, ValueError, TypeError):
        return None
    route = configuration_data(values) | {
        "purpose": stage,
        "version": row.version,
        # 摘要仅绑定随机化密文代次，不公布 Key 摘要/尾号，不含密文本身。
        "key_fingerprint": hashlib.sha256(row.encrypted_key.encode("utf-8")).hexdigest(),
        "allowed_hosts": sorted(allowed_hosts()),
    }
    return route, row


def snapshot(session: Session, stage: str) -> dict[str, Any] | None:
    """只返回已启用的固定用途非秘密参数；不解密、不建默认行、不发网络。"""
    with platform_scope(session):
        current = _current(session, stage)
        return current[0] if current else None


def _validated_key(session: Session, stage: str, route: dict[str, Any]) -> str:
    if not enabled():
        raise ExecutionError("semantic_disabled")
    current = _current(session, stage)
    # 精确比较整个快照，不允许调用者篡改已冻结的 timeout、单位或索引空间。
    if current is None or current[0] != route:
        raise ExecutionError("semantic_configuration_changed")
    assert current[1].encrypted_key is not None
    try:
        return reveal(current[1].encrypted_key)
    except VaultUnavailable:
        raise ExecutionError("semantic_vault_unavailable", 503) from None


def validate(session: Session, stage: str, route: dict[str, Any]) -> None:
    """许可前核对当前版本/域名/开关及密钥可解密；不创建客户端或许可。"""
    with platform_scope(session):
        _validated_key(session, stage, route)


def resolve(session: Session, stage: str, route: dict[str, Any]) -> Providers:
    """一次重验取得对应凭据，工厂仅装配；禁止缓存到任务、队列或 HTTP 响应。"""
    with platform_scope(session):
        key = _validated_key(session, stage, route)
        common = {
            "base_url": route["base_url"],
            "model_id": route["model_id"],
            "api_key": key,
            "timeout_seconds": route["timeout_seconds"],
            "allowed_hosts": tuple(route["allowed_hosts"]),
        }
        try:
            if stage == "memory_embedding":
                return Providers(
                    embedding=build_embedding(
                        EmbeddingAdapterConfig(
                            **common,
                            version=route["index_version"],
                            dimensions=route["dimensions"],
                            protocol=route["protocol"],
                        )
                    )
                )
            return Providers(
                rerank=build_rerank(
                    RerankAdapterConfig(**common, protocol=route["protocol"], usage_unit=route["usage_unit"])
                )
            )
        except (ProviderError, ValueError, TypeError):
            raise ExecutionError("semantic_configuration_changed") from None


class SemanticRuntime:
    """原 Accounting Runtime 的鸭子类型实现；只支持两个语义 stage。"""

    snapshot = staticmethod(snapshot)
    validate = staticmethod(validate)
    resolve = staticmethod(resolve)
