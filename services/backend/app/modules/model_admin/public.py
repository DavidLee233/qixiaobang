"""业务执行器唯一配置读取门面，普通业务接口不能借此列举平台配置或密钥。

只在内部组合根调用。临时平台 RLS 上下文在 finally 恢复，避免同事务其它
语句继承提升权限。快照不含密钥；执行前重新比对版本、允许主机、启用与删除
状态，再解密。配置变化后取消未执行任务，不把旧 Key 转发到新接收方。
"""

from contextlib import contextmanager
from collections.abc import Iterator
from typing import Any
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .config import validate_base_url
from .models import ModelControl, ModelProfile, ModelTaskRoute
from .vault import VaultUnavailable, reveal
from app.providers.adapters.factory import supports_chat


@contextmanager
def platform_scope(session: Session) -> Iterator[None]:
    pg = session.get_bind().dialect.name == "postgresql"
    previous = session.scalar(text("SELECT current_setting('qxb.platform_admin',true)")) if pg else None
    if pg:
        session.execute(text("SELECT set_config('qxb.platform_admin','true',true)"))
    try:
        yield
    finally:
        if pg and session.is_active:
            session.execute(
                text("SELECT set_config('qxb.platform_admin',:previous,true)"),
                # 空设置同样表示无权限；不能把调用方原来的空值改写成 false。
                # 事务已失败时交由外层 rollback，避免恢复 SQL 遮盖原始异常。
                {"previous": previous if previous is not None else ""},
            )


def default_chat_snapshot(session: Session, purpose: str = "decision") -> dict[str, Any] | None:
    """读取已经由平台管理员设置的默认路由，不自动选择第一条可用配置。"""
    with platform_scope(session):
        control = session.scalar(select(ModelControl).where(ModelControl.id == "main"))
        route = session.get(ModelTaskRoute, purpose)
        # 只有未建立决策专属路由时兼容旧显式默认配置；已显式解绑则停止执行。
        # 其它用途绝不默认沿用决策接收方，防止把新种类资料无意外发。
        profile_id = (
            route.profile_id
            if route
            else (control.default_profile_id if control and purpose == "decision" else None)
        )
        profile = session.get(ModelProfile, profile_id) if profile_id else None
        if not profile or profile.deleted or not profile.enabled or not profile.encrypted_key:
            return None
        # 由适配层的显式矩阵声明普通文本能力，不把“可保存配置”当作“可执行”。
        # 业务层不按厂商散落分支，也不自动回退到另一家造成未授权外发/重复费用。
        if not supports_chat(profile.vendor, profile.protocol, profile.output_limit_field):
            return None
        try:
            base = validate_base_url(profile.base_url)
        except ValueError:
            return None
        return {
            "profile_id": profile.id,
            "purpose": purpose,
            "route_version": route.version if route else 0,
            "control_version": control.version if control else 0,
            "profile_version": profile.version,
            "model_id": profile.model_id,
            "base_url": base,
            "timeout_seconds": profile.timeout_seconds,
            "vendor": profile.vendor,
            "protocol": profile.protocol,
            "output_limit_field": profile.output_limit_field,
        }


def chat_key(session: Session, snapshot: dict[str, Any]) -> str:
    """只给受信任执行器返回瞬时明文；禁止返回HTTP、队列、任务或配置快照。"""
    with platform_scope(session):
        current = default_chat_snapshot(session, str(snapshot.get("purpose", "decision")))
        if current is None or any(
            current.get(key) != snapshot.get(key)
            for key in (
                "profile_id",
                "route_version",
                "control_version",
            )
        ):
            raise VaultUnavailable
        profile = session.get(ModelProfile, snapshot["profile_id"])
        if (
            not profile
            or profile.deleted
            or not profile.enabled
            or not profile.encrypted_key
            or profile.version != snapshot["profile_version"]
            or profile.base_url != snapshot["base_url"]
            or profile.model_id != snapshot["model_id"]
            or profile.vendor != snapshot["vendor"]
            or profile.protocol != snapshot["protocol"]
            or profile.output_limit_field != snapshot["output_limit_field"]
            or not supports_chat(profile.vendor, profile.protocol, profile.output_limit_field)
        ):
            raise VaultUnavailable
        try:
            validate_base_url(profile.base_url)
        except ValueError:
            raise VaultUnavailable from None
        return reveal(profile.encrypted_key)
