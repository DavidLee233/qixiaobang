"""平台验证码通道。每种媒介只有一条当前路由，切厂商不可继承旧凭据。"""

import hmac
import json
import os
from pathlib import Path
from typing import Any
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.model_admin.config import operator_ids
from app.modules.model_admin.public import platform_scope
from . import delivery
from .application import now
from .contact_models import ChannelConfig
from .contact_schemas import Address, ProviderInput


def master() -> bytes:
    """专属离线根密钥，禁止使用模型密钥或随启动随机生成。地址索引必须跨实例稳定。"""
    try:
        with Path(os.environ["QXB_AUTH_KEY_FILE"]).open("rb") as f:
            key = f.read(128).strip()
        if len(key) != 44:
            raise ValueError
        Fernet(key)
        return key
    except (KeyError, ValueError, OSError):
        raise HTTPException(503, "账号验证服务尚未配置，请联系管理员") from None


def fingerprint(*parts: str) -> str:
    # 带域分离的不可逆盲索引，数据库不保留收件地址或六位码明文。
    return hmac.digest(master(), json.dumps(parts).encode(), "sha256").hex()


def require_operator(actor: Principal) -> None:
    if actor.user_id not in operator_ids():
        raise HTTPException(403, "仅平台运营管理员可管理验证码服务")


def view(row: ChannelConfig) -> dict[str, Any]:
    return {
        "channel": row.channel,
        "vendor": row.vendor,
        "signature": row.signature,
        "template": row.template,
        "app_id": row.app_id,
        "enabled": row.enabled,
        "daily_limit": row.daily_limit,
        "version": row.version,
        "has_key": bool(row.credential),
        "updated_at": row.updated_at,
    }


def list_channels(session: Session, actor: Principal) -> dict[str, Any]:
    require_operator(actor)
    with platform_scope(session):
        rows = [view(row) for key in ("phone", "email") if (row := session.get(ChannelConfig, key))]
    try:
        master()
        ready = True
    except HTTPException:
        ready = False
    return {
        "data": {
            "items": rows,
            "key_ready": ready,
            "live": os.getenv("QXB_AUTH_LIVE") == "1",
            "signup": os.getenv("QXB_AUTH_SIGNUP") == "1",
            "smtp_ready": bool(delivery.smtp_host()),
        }
    }


def save(session: Session, actor: Principal, body: ProviderInput) -> dict[str, Any]:
    """上层已复核操作员密码；版本防止并发覆盖。凭据和供应商一起加密并校验，
    SMTP 主机只由部署方指定，换主机后必须重填，不能通过改 URL 搬运旧密钥。
    """
    require_operator(actor)
    channel = "email" if body.vendor == "smtp" else "phone"
    smtp_host = ""
    if channel == "email":
        try:
            Address(channel="email", target=body.signature)
        except ValueError:
            raise HTTPException(422, "请填写正确的发件邮箱") from None
        # 以保存时的部署配置为准。即使暂时停用，也不能把新凭据绑定到空主机，
        # 否则部署 SMTP 后无法解封，还会覆盖原凭据。校验和加密共用本次读取值。
        # 在锁行、写入前拒绝，保留未部署时停用渠道、留空保留或显式清除旧凭据的能力。
        smtp_host = delivery.smtp_host()
        if not smtp_host and (body.enabled or body.key_id or body.secret):
            raise HTTPException(422, "未部署邮件服务器")
    elif (
        not body.signature.strip()
        or not body.template
        or (body.vendor == "tencent" and (not body.app_id or not body.template.isdigit()))
    ):
        raise HTTPException(422, "请填写短信签名、模板和对应厂商应用 ID")
    if bool(body.key_id) != bool(body.secret) or body.clear and (body.enabled or body.secret):
        raise HTTPException(422, "凭据须成对填写，清除时请先停用并留空")
    with platform_scope(session):
        row = session.get(ChannelConfig, channel, with_for_update=True)
        if body.version != (row.version if row else 0):
            raise HTTPException(409, "配置已更新，请重新载入")
        if row is None:
            row = ChannelConfig(channel=channel, credential="", vendor=body.vendor, version=0)
            session.add(row)
        if body.clear:
            row.credential = ""
        elif body.secret:
            row.credential = (
                Fernet(master())
                .encrypt(
                    json.dumps(
                        [
                            body.vendor,
                            smtp_host,
                            body.key_id,
                            body.secret,
                        ]
                    ).encode()
                )
                .decode()
            )
        elif row.vendor != body.vendor and row.credential:
            raise HTTPException(422, "切换厂商请重填凭据或明确清除")
        row.vendor, row.signature, row.template, row.app_id = (
            body.vendor,
            body.signature,
            body.template,
            body.app_id,
        )
        row.enabled, row.daily_limit = body.enabled, body.daily_limit
        row.version += 1
        row.updated_at, row.updated_by = now(), actor.user_id
        if row.enabled:
            unpack(row)
        session.flush()
        return {"data": view(row)}


def unpack(row: ChannelConfig) -> delivery.Route:
    try:
        vendor, host, identifier, secret = json.loads(Fernet(master()).decrypt(row.credential.encode()))
        if vendor != row.vendor or host != (delivery.smtp_host() if vendor == "smtp" else ""):
            raise ValueError
    except (ValueError, InvalidToken):
        raise HTTPException(503, "验证码投递凭据未就绪，请重新配置") from None
    return delivery.Route(vendor, row.signature, row.template, row.app_id, identifier, secret)
