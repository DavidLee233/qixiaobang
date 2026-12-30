"""设备准入与管理。通过锁定本人用户记录串行处理登录和撤销，名额由服务端核定。"""

import hmac
from datetime import timedelta
from typing import Any
from fastapi import HTTPException
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.commerce.public import has_active_subscription
from .application import digest, session_rows
from .models import LoginSession, User
from .schemas import Installation


BASE_LIMIT = 3
SUBSCRIPTION_LIMIT = 10


def capacity(s: Session, actor: Principal, *, for_admission: bool = False) -> int:
    if has_active_subscription(s, actor, for_admission=for_admission):
        return SUBSCRIPTION_LIMIT
    return BASE_LIMIT


def admit(s: Session, user: User, row: LoginSession, device: Installation) -> None:
    """所有新登录共用同一个闸门。先复核密码版本，再锁会话；刷新只锁会话，不反向锁用户。

    同安装重新认证时在同一事务废止旧令牌，再签发新记录；从不按显示名认设备。
    会员失效不主动踢人，超额期间禁止任何新增，原有安装允许续用。
    """
    from app.operations import context

    actor = Principal(user.id, user.tenant_id, user.role)
    context(s, actor)
    previous = user.password_hash
    current = s.get(User, user.id, with_for_update=True, populate_existing=True)
    if not current or not current.active or current.password_hash != previous:
        raise HTTPException(401, "账号状态已变更，请重新登录")
    sessions = session_rows(s, user.id, active_only=True, lock=True)
    row.device_hash = digest(user.id + ":" + device.device_id) if device.device_id else None
    row.device_name = (device.device_name or "").strip() or "未命名设备"
    same = [old for old in sessions if row.device_hash and old.device_hash == row.device_hash]
    if same:
        for old in same:
            old.revoked = True
        return

    # 只有新增第 4 至第 10 台才依赖订阅。先等会话锁，再确认权益，避免刷新等待
    # 期间占住订阅；达到绝对上限后只读当前档位以给出准确提示，不阻塞退款。
    count = len(sessions)
    if count < BASE_LIMIT:
        return
    limit = capacity(s, actor, for_admission=count < SUBSCRIPTION_LIMIT)
    if count >= limit:
        raise HTTPException(
            409,
            {
                "code": "DEVICE_LIMIT",
                "message": f"已达到 {limit} 台登录设备上限，请先在已登录设备中退出一台，再重新登录。",
            },
        )


def listing(s: Session, actor: Principal, token: str) -> dict[str, Any]:
    # 只暴露可撤销的记录 ID 和展示信息。旧版本以访问截止时间反推签发时间。
    rows = session_rows(s, actor.user_id, active_only=True, lock=False)
    items = [
        {
            "id": r.id,
            "device_name": r.device_name or "旧版客户端",
            "last_active": r.last_active or r.access_until - timedelta(minutes=30),
            "current": hmac.compare_digest(r.access_hash, digest(token)),
        }
        for r in rows
    ]
    items.sort(key=lambda x: (x["current"], x["last_active"]), reverse=True)
    return {"data": {"limit": capacity(s, actor), "items": items}}


def revoke(s: Session, actor: Principal, token: str, device_id: str | None = None) -> dict[str, Any]:
    """持锁重新核对发起端。只允许本人撤销；重复退出其他设备是幂等操作。"""
    s.get(User, actor.user_id, with_for_update=True)
    rows = session_rows(s, actor.user_id, active_only=True, lock=True)
    source = next((r for r in rows if r.access_hash == digest(token)), None)
    if not source:
        raise HTTPException(401, "登录已失效")
    for r in rows:
        if r.id == (device_id or source.id):
            if device_id and r is source:
                raise HTTPException(409, "请使用退出本机")
            r.revoked = True
    s.flush()
    return {"data": {"logged_out": True}}
