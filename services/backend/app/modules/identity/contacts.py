"""统一身份用例。手机号和邮箱只是同一用户的两种已验证凭据，不从资料推断绑定，不合并企业。"""

import os
import uuid
from typing import Any
from argon2.exceptions import VerificationError
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core import Principal
from . import challenges as otp
from .application import digest, dummy_hash, hasher, issue, now, revoke_user_sessions
from .contact_models import Contact
from .contact_schemas import Address, ContactLogin, Confirm, Register
from .models import User, Invite


def verify_password(user: User | None, password: str, *, logged_in: bool = False) -> None:
    """用相同成本处理不存在的账号；已登录敏感操作失败不应触发客户端 401 全局退出。"""
    try:
        valid: bool = hasher.verify(user.password_hash if user else dummy_hash, password)
    except VerificationError:
        valid = False
    if not valid or not user or not user.active:
        raise HTTPException(403 if logged_in else 401, "账号或密码错误")


def confirm_password(s: Session, actor: Principal, password: str) -> None:
    otp.password_gate("confirm:" + actor.user_id, actor.user_id)
    verify_password(
        s.get(User, actor.user_id, with_for_update=True, populate_existing=True), password, logged_in=True
    )


def validate_new(password: str) -> None:
    # 只约束注册与重置；不能把已部署内测账号锁在外面。
    if len(password.strip()) < 10 or len(set(password)) < 4 or password.isdecimal():
        raise HTTPException(422, "请设置至少 10 位、非纯数字且含至少 4 种不同字符的密码")


def attach(s: Session, user: User, body: Address) -> None:
    """原子占用用户渠道与全局地址两个唯一位。并发冲突由数据库回滚，绝不转移旧绑定。"""
    if s.scalar(
        select(Contact).where(
            (Contact.fingerprint == otp.key(body))
            | ((Contact.user_id == user.id) & (Contact.channel == body.channel))
        )
    ):
        raise HTTPException(409, "该登录方式已绑定，请直接登录或使用找回密码")
    s.add(
        Contact(
            user_id=user.id,
            channel=body.channel,
            fingerprint=otp.key(body),
            masked=body.mask(),
            verified_at=now(),
        )
    )
    s.flush()


def register(s: Session, body: Register) -> dict[str, Any]:
    from app.operations import context
    from app.modules.workspace.application import LEGAL_VERSION

    if not body.consent:
        raise HTTPException(422, "请阅读并同意用户协议和隐私政策")
    validate_new(body.password)
    if not body.invite_token and os.getenv("QXB_AUTH_SIGNUP") != "1":
        raise HTTPException(403, "当前仅开放邀请注册，请填写邀请令牌")
    otp.consume(otp.slot(s, body, "register"), body.code)
    tenant, role = str(uuid.uuid4()), "admin"
    if body.invite_token:
        invite = s.scalar(
            select(Invite).where(Invite.token_hash == digest(body.invite_token)).with_for_update()
        )
        if not invite or invite.used or invite.expires_at <= now():
            raise HTTPException(409, "邀请无效或已使用")
        invite.used = True
        tenant, role = invite.tenant_id, invite.role
    # 自助注册只能建立独立企业；既不能提交目标租户，也不会取得平台运营权限。
    user = User(
        id=str(uuid.uuid4()),
        username="contact-" + uuid.uuid4().hex,
        password_hash=hasher.hash(body.password),
        tenant_id=tenant,
        role=role,
    )
    s.add(user)
    s.flush()
    attach(s, user, body)
    context(s, Principal(user.id, tenant, role)).accept_consent(LEGAL_VERSION, 0)
    return issue(s, user, device=body)


def login(s: Session, body: ContactLogin, ip: str) -> dict[str, Any]:
    if body.password:
        otp.password_gate(otp.key(body), ip)
    user = otp.owner(s, body)
    if body.code:
        otp.consume(otp.slot(s, body, "login"), body.code)
    else:
        verify_password(user, body.password or "")
    if not user or not user.active:
        raise HTTPException(401, "登录信息无效，请检查账号或注册")
    return issue(s, user, device=body)


def reset(s: Session, body: Confirm) -> dict[str, Any]:
    """先验证收件权；在与账号处置一致的锁顺序下换密并撤销全部登录，旧码同时作废。"""
    from app.operations import context
    from app.modules.notification_delivery.public import revoke_account

    validate_new(body.password)
    user = otp.owner(s, body)
    proof = otp.slot(s, body, "reset")
    otp.consume(proof, body.code)
    if not user or not user.active:
        raise HTTPException(400, "验证信息无效或账号不可用")
    actor = Principal(user.id, user.tenant_id, user.role)
    context(s, actor).store.lock()
    s.refresh(user, with_for_update=True)
    if not user.active or otp.slot(s, body, "reset") != proof:
        raise HTTPException(409, "账号状态已更新，请重新验证")
    user.password_hash = hasher.hash(body.password)
    revoke_user_sessions(s, user.id)
    revoke_account(s, actor)
    return {"data": {"reset": True}}


def list_contacts(s: Session, actor: Principal) -> dict[str, Any]:
    values: dict[str, Any] = {"phone": None, "email": None}
    for row in s.scalars(select(Contact).where(Contact.user_id == actor.user_id)):
        values[row.channel] = row.masked
    return {"data": values}


def bind(s: Session, actor: Principal, body: Confirm) -> dict[str, Any]:
    confirm_password(s, actor, body.password)
    otp.consume(otp.slot(s, body, "bind", actor.user_id), body.code)
    user = s.get(User, actor.user_id)
    assert user is not None
    attach(s, user, body)
    return list_contacts(s, actor)
