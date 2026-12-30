"""认证 HTTP 入口：仅负责 DTO、身份注入和应用用例转发。"""

from typing import Any
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from .challenges import password_gate
from sqlalchemy.orm import Session
from app.core import Principal, bearer, db, principal
from . import application as service
from .schemas import Login, Accept, Refresh

router = APIRouter(prefix="/auth", tags=["identity"])


def transaction_actor(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(db, scope="function"),
) -> Principal:
    """身份写接口需在回执前提交。沿用共享鉴权及写守卫，并与用例共用同一事务。

    只改变路由端的依赖作用域会另开一个会话，丢失鉴权注入的租户上下文和锁。
    流式接口仍使用原来的请求级依赖，不延长或缩短其生命周期。
    """
    return principal(request, credentials, session)


# 认证签发/轮换必须在HTTP成功响应之前提交，否则客户端立即用新令牌可能读不到会话。
# 这些入口返回普通JSON，不需要把事务保留到流式响应结束。
@router.post("/login", operation_id="login")
def login(body: Login, request: Request, session: Session = Depends(db, scope="function")) -> dict[str, Any]:
    password_gate("user:" + body.username, request.client.host if request.client else "unknown")
    return service.login(body, session)


@router.post("/invitations/accept", operation_id="acceptInvite", status_code=201)
def accept(body: Accept, session: Session = Depends(db, scope="function")) -> dict[str, Any]:
    return service.accept(body, session)


@router.post("/refresh", operation_id="refreshSession")
def refresh(body: Refresh, session: Session = Depends(db, scope="function")) -> dict[str, Any]:
    return service.refresh(body, session)


@router.post("/logout", operation_id="logout")
def logout(
    actor: Principal = Depends(transaction_actor), session: Session = Depends(db, scope="function")
) -> dict[str, Any]:
    return service.logout(actor, session)
