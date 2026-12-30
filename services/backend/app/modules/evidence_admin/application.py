"""外部资料平台配置用例。只有部署指定的运营者可读、保存、发布、停用和离线检查。

请求事务负责最终提交。写入先按版本比较，再由数据库条件更新或主键冲突判定
并发胜者。审计与配置同时提交，任何失败均向外传播回滚，禁止在此创建真实请求。
"""

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.modules.model_admin.config import operator_ids
from app.modules.model_admin.models import ModelAudit
from app.modules.model_admin.public import platform_scope
from app.modules.model_admin.vault import VaultUnavailable
from app.modules.task_execution.domain import ExecutionError

from .catalog import catalog
from .credentials import open_key, protect
from .metering import lock_kind, usage
from .models import EvidenceConfig
from .policy import ADAPTERS, ENDPOINTS, deployment_hosts, key_present, storage_ready, validate
from .schemas import Configuration, DraftInput, Kind, Options, ProbeResult, PublicOptions, KINDS


def require_operator(actor_id: str) -> None:
    if actor_id not in operator_ids():
        raise ExecutionError("PLATFORM_ADMIN_REQUIRED", 403)


def _current(
    session: Session, actor_id: str, kind: Kind, version: int | None = None
) -> EvidenceConfig | None:
    """调用方已进入临时平台作用域。重复检查授权，避免未来绕过 HTTP 入口。"""
    require_operator(actor_id)
    if kind not in KINDS:
        raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
    row = session.scalar(
        select(EvidenceConfig).where(EvidenceConfig.kind == kind).execution_options(populate_existing=True)
    )
    if version is not None and (row.version if row else 0) != version:
        raise ExecutionError("EVIDENCE_VERSION_CONFLICT")
    return row


def _visible(values: dict[str, Any] | None, encrypted: str | None) -> PublicOptions | None:
    if values is None:
        return None
    return PublicOptions(**Options.model_validate(values).model_dump(), has_api_key=bool(encrypted))


def read(session: Session, actor_id: str, kind: Kind) -> Configuration:
    """只提供非秘密字段。草稿的版本、凭据和启用状态分别展示，避免误判已经切换。"""
    require_operator(actor_id)
    with platform_scope(session):
        row = _current(session, actor_id, kind)
        published = row.published_version if row else 0
        return Configuration(
            kind=kind,
            usage=usage(session, kind),
            version=row.version if row else 0,
            published_version=published,
            state="deployment" if not published else ("enabled" if row and row.published else "disabled"),
            adapter=ADAPTERS[kind],
            providers=[entry.provider for entry in catalog(kind)],
            endpoint=ENDPOINTS[kind],
            storage_ready=storage_ready(),
            deployment_key_present=key_present(kind),
            allowed_hosts=list(deployment_hosts("QXB_OCR_HOSTS"))
            if kind == "ocr"
            else list(deployment_hosts("QXB_EVIDENCE_WEB_HOSTS"))
            if kind == "web"
            else [],
            draft=_visible(row.draft, row.draft_key) if row else None,
            published=_visible(row.published, row.published_key) if row else None,
        )


def _update(
    session: Session, actor_id: str, kind: Kind, version: int, action: str, **changes: Any
) -> Configuration:
    """只把同一能力的创建冲突转成 409。后续更新禁止覆盖另一管理员已提交的版本。

    首次写也直接加入外层事务，避免某些本地 SQLite 驱动在此前只有查询时
    把第一个保存点当成整笔事务提前提交，导致审计失败后留下孤立的发布行。
    """
    columns = dict(changes, version=version + 1, updated_at=datetime.now(UTC))
    if version == 0:
        written = session.scalar(
            insert(EvidenceConfig)
            .values(kind=kind, **columns)
            .on_conflict_do_nothing(index_elements=["kind"])
            .returning(EvidenceConfig.version)
        )
    else:
        written = session.scalar(
            update(EvidenceConfig)
            .where(EvidenceConfig.kind == kind, EvidenceConfig.version == version)
            .values(**columns)
            .returning(EvidenceConfig.version)
            .execution_options(synchronize_session=False)
        )
    # INSERT 的 rowcount 在不同驱动下可能未知，显式取回写入版本才能判断竞争结果。
    if written != version + 1:
        raise ExecutionError("EVIDENCE_VERSION_CONFLICT")
    session.add(ModelAudit(actor_id=actor_id, action="evidence_" + action, target_id=f"{kind}:{version + 1}"))
    session.flush()
    return read(session, actor_id, kind)


def save(session: Session, actor_id: str, kind: Kind, values: DraftInput) -> Configuration:
    """保存不影响当前执行版。留空保留同一能力的草稿密钥，切到挂载文件须显式清除。"""
    require_operator(actor_id)
    with platform_scope(session):
        row = _current(session, actor_id, kind, values.version)
        validate(kind, values)
        # 旧客户端不知道 limits，重存密钥或超时时不能把限额悄悄恢复为默认值。
        # 已经定价后，删空金额不能解除保护；免费服务需运营者明确填 0。
        previous = (row.draft or row.published) if row else None
        prior = Options.model_validate(previous) if previous else None
        if prior:
            # 老客户端不认识 provider。必须显式发 null 表示切回内置，不能让
            # 老页面的普通超时编辑悄悄改变收件人，即使草稿暂时没有 Key。
            if prior.provider and "provider" not in values.model_fields_set:
                raise ExecutionError("EVIDENCE_PROVIDER_INVALID", 422)
            limits = prior.limits
            if "limits" not in values.model_fields_set:
                values = values.model_copy(update={"limits": limits})
            elif limits.unit_cost_fen is not None and values.limits.unit_cost_fen is None:
                raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
        key = values.api_key.get_secret_value() if values.api_key else ""
        encrypted = row.draft_key if row else None
        # 只有同一收件人可留空保留密钥。换协议或 PDF 签名域名也要重新提供。
        changed = (
            prior is None
            or prior.provider != values.provider
            or (kind == "ocr" and prior.hosts != values.hosts)
        )
        if changed and encrypted and not (key or values.clear_key):
            raise ExecutionError("EVIDENCE_KEY_CLEAR_REQUIRED", 422)
        if (key and (values.clear_key or values.credential != "vault")) or (
            kind == "web" and values.clear_key
        ):
            raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
        if values.clear_key:
            encrypted = None
        elif key:
            try:
                encrypted = protect(key, values.provider)
            except VaultUnavailable:
                raise ExecutionError("EVIDENCE_VAULT_UNAVAILABLE", 503) from None
        if encrypted and values.credential != "vault":
            raise ExecutionError("EVIDENCE_KEY_CLEAR_REQUIRED", 422)
        return _update(
            session,
            actor_id,
            kind,
            values.version,
            "draft",
            draft=values.model_dump(include=set(Options.model_fields)),
            draft_key=encrypted,
        )


def _draft(row: EvidenceConfig | None, kind: Kind) -> Options:
    if row is None or row.draft is None:
        raise ExecutionError("EVIDENCE_DRAFT_REQUIRED", 409)
    options = Options.model_validate(row.draft)
    validate(kind, options)
    return options


def switch(
    session: Session, actor_id: str, kind: Kind, version: int, action: Literal["publish", "disable"]
) -> Configuration:
    """明确停用无需可用密钥或正常上游。保留草稿，但清除发布版凭据且不回退部署。

    发布前本地验证密文可解，挂载凭据只查文件存在。两种情况均不验证供应商账号。
    已有的部署开关、企业范围、上传/结果域名和用户授权继续由每次执行检查。
    """
    require_operator(actor_id)
    with platform_scope(session):
        # 与出站许可按能力串行；草稿编辑仍只依赖 version 条件更新。
        lock_kind(session, kind)
        row = _current(session, actor_id, kind, version)
        if action == "disable":
            return _update(
                session,
                actor_id,
                kind,
                version,
                action,
                published_version=version + 1,
                published=None,
                published_key=None,
            )
        if action != "publish":
            raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
        options = _draft(row, kind)
        assert row is not None
        if options.credential == "vault":
            if not row.draft_key:
                raise ExecutionError("EVIDENCE_KEY_REQUIRED", 422)
            try:
                open_key(row.draft_key, options.provider)
            except VaultUnavailable:
                raise ExecutionError("EVIDENCE_VAULT_UNAVAILABLE", 503) from None
        if options.credential == "deployment" and not key_present(kind):
            raise ExecutionError("EVIDENCE_KEY_REQUIRED", 422)
        if (
            kind == "document"
            and not options.provider
            and not (
                deployment_hosts("QXB_MINERU_UPLOAD_HOSTS") and deployment_hosts("QXB_MINERU_RESULT_HOSTS")
            )
        ):
            raise ExecutionError("EVIDENCE_HOSTS_INVALID", 422)
        return _update(
            session,
            actor_id,
            kind,
            version,
            action,
            published_version=version + 1,
            published=options.model_dump(),
            published_key=row.draft_key,
        )


def probe(session: Session, actor_id: str, kind: Kind, version: int) -> ProbeResult:
    """只检查已保存草稿及协议转换，不打开业务凭据、不出站，不变更发布版本。"""
    from .probes import exercise

    require_operator(actor_id)
    with platform_scope(session):
        options = _draft(_current(session, actor_id, kind, version), kind)
    try:
        return exercise(kind, version, options)
    except Exception:
        raise ExecutionError("EVIDENCE_PROBE_FAILED", 422) from None
