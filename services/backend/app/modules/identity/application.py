"""身份应用用例：一个请求一个数据库事务，邀请和令牌轮换均先锁定再修改。

成熟密码库负责密码校验；数据库仅存令牌摘要。所有权限主体由账号查询产生，
不接受客户端声明。业务失败抛出统一 HTTP 错误，由组合根转换并回滚事务。
"""

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core import Principal
from .models import User, LoginSession, Invite
from .schemas import Login, Accept, Refresh, Installation


def now() -> datetime:
    return datetime.now(timezone.utc)


def maintenance_subjects(session: Session, offset: int, limit: int = 100) -> list[Principal]:
    """供私有维护队列分批取身份ID，不返回用户名、密码摘要或登录凭据。

    同时包含已停用账号，以便回收其过期文件；只读目录并不授予任何HTTP操作者
    跨用户权限。队列逐主体设置事务RLS并隔离失败，不保留跨用户长事务。
    """
    rows = session.scalars(select(User).order_by(User.id).offset(offset).limit(min(limit, 100)))
    return [Principal(user.id, user.tenant_id, user.role) for user in rows]


def processing_identity_active(session: Session, actor: Principal) -> bool:
    """受信后台任务发送前核对账号仍有效；不接受队列伪造跨企业身份或权限。"""
    user = session.get(User, actor.user_id)
    return bool(user and user.active and user.tenant_id == actor.tenant_id)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


hasher = PasswordHasher()
dummy_hash = hasher.hash(secrets.token_urlsafe(32))


def authenticate(session: Session, token: str) -> Principal:
    """每次访问都查会话及账号状态，不靠客户端角色或租户声明。"""
    login = session.scalar(
        select(LoginSession).where(
            LoginSession.access_hash == digest(token),
            LoginSession.revoked.is_(False),
            LoginSession.access_until > now(),
        )
    )
    user = session.get(User, login.user_id) if login else None
    if not user or not user.active:
        raise HTTPException(401, "登录失效，请重新登录")
    return Principal(user.id, user.tenant_id, user.role)


def issue(
    session: Session, user: User, existing: LoginSession | None = None, *, device: Installation | None = None
) -> dict[str, Any]:
    """刷新时原记录锁定并轮换两种令牌，原访问令牌同时失效。"""
    access, refresh = secrets.token_urlsafe(40), secrets.token_urlsafe(48)
    row = existing or LoginSession(id=str(uuid.uuid4()), user_id=user.id)
    if existing is None:
        from .devices import admit

        admit(session, user, row, device or Installation())
    row.last_active = now()
    row.access_hash, row.refresh_hash = digest(access), digest(refresh)
    row.access_until, row.refresh_until = now() + timedelta(minutes=30), now() + timedelta(days=7)
    session.add(row)
    session.flush()
    return {
        "data": {
            "access_token": access,
            "refresh_token": refresh,
            "user_id": user.id,
            "tenant_id": user.tenant_id,
            "role": user.role,
        }
    }


def session_rows(session: Session, user_id: str, *, active_only: bool, lock: bool) -> list[LoginSession]:
    """查询本人未撤销的行。多行写入方先锁用户，再按相同的主键顺序锁会话。

    设备占位看刷新期限，访问令牌过期仍可续期。整户撤销则包含已过期但尚未标记
    的行，跳过已撤销的历史。锁后覆盖本事务鉴权时可能缓存的旧令牌，避免把并发
    刷新前的访问令牌误认作当前设备。普通列表查询不加锁。
    """
    stmt = select(LoginSession).where(LoginSession.user_id == user_id, LoginSession.revoked.is_(False))
    if active_only:
        stmt = stmt.where(LoginSession.refresh_until > now())
    if lock:
        stmt = stmt.order_by(LoginSession.id).with_for_update().execution_options(populate_existing=True)
    return list(session.scalars(stmt))


def _revoke_all(session: Session, user_id: str, *, deactivate: bool) -> None:
    """与准入共用用户行作为串行化点，等锁返回后用下一条查询看见期间提交的新会话。

    涉及工作区时，调用方已先取本人作用域锁。这里不反向申请工作区锁，也不自行
    提交。仅取锁、不重新填充用户属性，以保留重置密码用例在同一事务内的修改。
    """
    user = session.get(User, user_id, with_for_update=True)
    if deactivate and user is not None:
        user.active = False
    for row in session_rows(session, user_id, active_only=False, lock=True):
        row.revoked = True


def deactivate_user(session: Session, user_id: str) -> None:
    """供注销用例调用；同事务停用账号并撤销所有会话。"""
    _revoke_all(session, user_id, deactivate=True)


def revoke_user_sessions(session: Session, user_id: str) -> None:
    """退出全部、撤回同意或重置密码时撤销所有会话，保留账号状态。"""
    _revoke_all(session, user_id, deactivate=False)


def delete_account(session: Session, user_id: str, password: str) -> None:
    """重新认证注销；企业仍有其他成员时禁止唯一管理员直接消失。"""
    user = session.scalar(select(User).where(User.id == user_id).with_for_update())
    if not user or not user.active:
        raise HTTPException(401, "账号已停用")
    try:
        hasher.verify(user.password_hash, password)
    except VerificationError:
        raise HTTPException(403, "请确认账号密码")
    if user.role == "admin":
        members = list(
            session.scalars(select(User).where(User.tenant_id == user.tenant_id, User.active.is_(True)))
        )
        if len(members) > 1 and sum(row.role == "admin" for row in members) == 1:
            raise HTTPException(409, "请先转交企业管理员身份")
    deactivate_user(session, user_id)


def login(body: Login, session: Session) -> dict[str, Any]:
    user = session.scalar(select(User).where(User.username == body.username))
    try:
        hasher.verify(user.password_hash if user else dummy_hash, body.password)
    except VerificationError:
        raise HTTPException(401, "账号或密码错误")
    if not user or not user.active:
        raise HTTPException(401, "账号或密码错误")
    return issue(session, user, device=body)


def accept(body: Accept, session: Session) -> dict[str, Any]:
    invite = session.scalar(
        select(Invite).where(Invite.token_hash == digest(body.invite_token)).with_for_update()
    )
    if not invite or invite.used or invite.expires_at <= now():
        raise HTTPException(409, "邀请无效或已使用")
    if session.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(409, "账号已存在")
    user = User(
        id=str(uuid.uuid4()),
        username=body.username,
        password_hash=hasher.hash(body.password),
        tenant_id=invite.tenant_id,
        role=invite.role,
    )
    session.add(user)
    invite.used = True
    session.flush()
    return issue(session, user, device=body)


def refresh(body: Refresh, session: Session) -> dict[str, Any]:
    row = session.scalar(
        select(LoginSession).where(LoginSession.refresh_hash == digest(body.refresh_token)).with_for_update()
    )
    user = session.get(User, row.user_id) if row else None
    if not row or row.revoked or row.refresh_until <= now() or not user or not user.active:
        raise HTTPException(401, "登录已失效")
    return issue(session, user, row)


def logout(actor: Principal, session: Session) -> dict[str, Any]:
    # 通知清理先取本人工作区锁，再锁用户与会话。任一环节失败由请求事务一起回滚。
    from app.modules.notification_delivery.public import revoke_account

    revoke_account(session, actor)
    revoke_user_sessions(session, actor.user_id)
    return {"data": {"logged_out": True}}
