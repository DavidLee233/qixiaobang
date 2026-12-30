"""持久诊断队列领取/结束：网络不占数据库事务，不自动重复可能收费的请求。

调度器只发送唤醒意图；数据库queued行才是事实。单例control锁串行领取，
同一时间全平台最多一个running诊断。进程崩溃后超过120秒标unknown，
不自动重试；调用可能已计费，需管理员重新确认新测试意图。
"""

from dataclasses import asdict
from datetime import timedelta
from typing import Any
from pydantic import SecretStr, ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from app.core import engine
from app.modules.model_admin.application import audit, control
from app.modules.model_admin.config import allowed_hosts, live_enabled, operator_ids, validate_base_url
from app.modules.model_admin.models import ModelDiagnostic, ModelProfile, utcnow
from app.modules.model_admin.probes import ProbeConfig, run_probe
from app.modules.model_admin.vault import VaultUnavailable, reveal


def scope(session: Session) -> None:
    """仅后台受信进程使用；绝不从消息载荷接受运营身份或目标URL。"""
    session.execute(text("SELECT set_config('qxb.platform_admin','true',true)"))


def claim() -> tuple[str, ProbeConfig] | None:
    """短事务冻结配置快照；测试途中修改只影响后续请求，不外泄Key给队列。"""
    with Session(engine) as session, session.begin():
        scope(session)
        control(session, lock=True)
        current = utcnow()
        running = session.scalars(select(ModelDiagnostic).where(ModelDiagnostic.state == "running")).all()
        for item in running:
            if item.updated_at < current - timedelta(seconds=120):
                item.state = "unknown"
                item.result = {"error_code": "worker_interrupted_billing_unknown"}
                item.updated_at = current
                audit(session, item.actor_id, "diagnostic_unknown", item.id)
            else:
                return None
        queued = session.scalar(
            select(ModelDiagnostic)
            .where(ModelDiagnostic.state == "queued")
            .order_by(ModelDiagnostic.created_at, ModelDiagnostic.id)
            .limit(1)
        )
        if queued is None:
            return None
        profile = session.get(ModelProfile, queued.profile_id)
        reason = None
        if queued.actor_id not in operator_ids():
            reason = "operator_revoked"
        elif not live_enabled():
            reason = "live_tests_disabled"
        elif (
            profile is None
            or profile.deleted
            or not profile.enabled
            or profile.version != queued.profile_version
        ):
            reason = "profile_changed"
        elif not profile.encrypted_key:
            reason = "missing_key"
        if reason is not None:
            queued.state, queued.result, queued.updated_at = "cancelled", {"error_code": reason}, current
            audit(session, queued.actor_id, "diagnostic_cancelled", queued.id)
            return None
        assert profile is not None and profile.encrypted_key is not None
        try:
            base = validate_base_url(profile.base_url)
            key = reveal(profile.encrypted_key)
        except (ValueError, VaultUnavailable):
            queued.state, queued.result, queued.updated_at = (
                "blocked",
                {"error_code": "configuration_unavailable"},
                current,
            )
            audit(session, queued.actor_id, "diagnostic_blocked", queued.id)
            return None
        # 协议和cap已由输入DTO验证；这里重新校验历史数据库内容，不信任旧版本。
        from app.modules.model_admin.schemas import ProfileInput

        try:
            values = ProfileInput(
                **{
                    field: getattr(profile, field)
                    for field in (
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
                }
            )
        except ValidationError:
            queued.state, queued.result, queued.updated_at = (
                "blocked",
                {"error_code": "configuration_unavailable"},
                current,
            )
            audit(session, queued.actor_id, "diagnostic_blocked", queued.id)
            return None
        queued.state, queued.updated_at = "running", current
        audit(session, queued.actor_id, "diagnostic_started", queued.id)
        configuration = ProbeConfig(
            protocol=values.protocol,
            base_url=base,
            model_id=values.model_id,
            api_key=SecretStr(key),
            max_output_tokens={"availability": 32, "latency": 128, "throughput": 256}[queued.mode],
            output_limit_field=values.output_limit_field,
            timeout_seconds=values.timeout_seconds,
            allowed_hosts=tuple(allowed_hosts()),
        )
        return queued.id, configuration


def finish(diagnostic_id: str, result: dict[str, Any]) -> None:
    """独立短事务保存纯指标；已被维护标unknown时不覆盖未知计费状态。"""
    with Session(engine) as session, session.begin():
        scope(session)
        item = session.get(ModelDiagnostic, diagnostic_id, with_for_update=True)
        if item is None or item.state != "running":
            return
        status = result.get("status")
        item.state = "succeeded" if status == "success" else "blocked" if status == "blocked" else "failed"
        item.result = result
        item.updated_at = utcnow()
        audit(session, item.actor_id, "diagnostic_finished", item.id)


def process_one() -> dict[str, int]:
    """Worker入口只处理一个固定合成样本；无参数、不接收凭据或URL消息。"""
    work = claim()
    if work is None:
        return {"processed": 0}
    diagnostic_id, configuration = work
    # 正式传输在独立模块装配；网络对象只在领取事务提交以后创建，
    # 连接关闭后再开启finish事务。没有普通HTTP客户端的降级通道。
    from app.modules.model_admin.transport import PinnedSender

    result = run_probe(configuration, sender=PinnedSender(configuration.allowed_hosts))
    finish(diagnostic_id, asdict(result))
    return {"processed": 1}
