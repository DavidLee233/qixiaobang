"""一次性验证、短期频控与投递编排。数据库只保存不可逆证明，不提供查看验证码入口。"""

import hmac
import os
import secrets
import uuid
from datetime import timedelta
from typing import Any
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from app.core import engine
from app.modules.model_admin.public import platform_scope
from . import delivery
from .application import digest, now
from .channel_admin import fingerprint, unpack
from .contact_models import Challenge, Contact, Limit, ChannelConfig
from .contact_schemas import Address, Send
from .models import User


def key(body: Address) -> str:
    return fingerprint("contact", body.channel, body.target)


def owner(s: Session, body: Address) -> User | None:
    return s.scalar(
        select(User)
        .join(Contact, Contact.user_id == User.id)
        .where(Contact.fingerprint == key(body), Contact.channel == body.channel)
    )


def slot(s: Session, body: Address, purpose: str, uid: str = "") -> str:
    """绑定码与登录主体绑定。重置和登录码随密码版本变化，不能在重置后继续使用；
    注册前申请的重置码也不能用于后来才取得该地址的用户。
    """
    user = owner(s, body) if purpose in ("login", "reset") else None
    return fingerprint(
        "slot", purpose, key(body), user.id if user else uid, user.password_hash if user else ""
    )


def charge(s: Session, name: str, seconds: int, maximum: int) -> None:
    # 先插入再行锁，确保多个 API 进程共享同一限额；失败不自动重试付费投递。
    at = now()
    bucket = digest("identity:" + name)
    s.execute(insert(Limit).values(bucket=bucket, expires=at, total=0).on_conflict_do_nothing())
    row = s.get(Limit, bucket, with_for_update=True)
    assert row is not None
    if row.expires <= at:
        row.total = 0
        row.expires = at + timedelta(seconds=seconds)
    if row.total >= maximum:
        raise HTTPException(429, "操作过于频繁，请稍后再试")
    row.total += 1


def prune(s: Session) -> None:
    # 仅取少量过期记录，跳过并发使用的行，防止单次访问无界清理。
    for table, pk in ((Limit, Limit.bucket), (Challenge, Challenge.slot)):
        stale = select(pk).where(table.expires <= now()).limit(32).with_for_update(skip_locked=True)
        s.execute(delete(table).where(pk.in_(stale)).execution_options(synchronize_session=False))


def password_gate(identifier: str, ip: str) -> None:
    """先提交节流计数再进行昂贵密码校验，错误响应不会回滚失败次数。"""
    with Session(engine) as s, s.begin():
        prune(s)
        charge(s, "pwd:" + identifier, 300, 30)
        charge(s, "pwd-ip:" + ip, 300, 300)


def send(body: Send, ip: str, uid: str) -> dict[str, Any]:
    """预留限额、提交挑战、无事务投递、回执激活。超时和崩溃均按未送达拒绝；
    迟到的旧回执不能激活重发后的新码。响应与地址是否已有账号无关。
    """
    if os.getenv("QXB_AUTH_LIVE") != "1":
        raise HTTPException(503, "验证码服务尚未开放，请联系平台管理员")
    nonce = str(uuid.uuid4())
    code = f"{secrets.randbelow(1000000):06d}"
    with Session(engine) as s, s.begin():
        with platform_scope(s):
            config = s.get(ChannelConfig, body.channel)
            if not config or not config.enabled:
                raise HTTPException(503, "该验证码通道尚未启用")
            route = unpack(config)
            daily = config.daily_limit
        prune(s)
        address = key(body)
        charge(s, "cool:" + address, 60, 1)
        charge(s, "daily:" + address, 86400, 12)
        charge(s, "ip:" + ip, 3600, 60)
        charge(s, "vendor:" + body.channel, 86400, daily)
        token = slot(s, body, body.purpose, uid)
        s.merge(
            Challenge(
                slot=token,
                nonce=nonce,
                proof=fingerprint("code", token, nonce, code),
                delivered=False,
                attempts=0,
                expires=now() + timedelta(minutes=5),
            )
        )
    if not delivery.deliver(route, body.target, body.purpose, code):
        raise HTTPException(503, "验证码暂未送达，请稍后重新获取")
    with Session(engine) as s, s.begin():
        current = s.get(Challenge, token, with_for_update=True)
        if not current or current.nonce != nonce or current.expires <= now():
            raise HTTPException(409, "验证码已过期，请重新获取")
        current.delivered = True
    return {"data": {"sent": True, "retry_after": 60, "expires_in": 300}}


def consume(token: str, code: str) -> None:
    """独立短事务锁定并消费。先提交再报告错误，避免回滚恢复错误次数或复用成功码。"""
    passed = False
    with Session(engine) as s, s.begin():
        row = s.get(Challenge, token, with_for_update=True)
        if row and row.delivered and row.expires > now() and row.attempts < 5:
            row.attempts += 1
            passed = hmac.compare_digest(row.proof, fingerprint("code", token, row.nonce, code))
            if passed or row.attempts >= 5:
                s.delete(row)
    if not passed:
        raise HTTPException(400, "验证码错误或已失效，请重新获取")
