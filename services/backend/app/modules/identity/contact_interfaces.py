"""账号安全与投递管理 HTTP 入口。未登录用例不信任请求中的身份和转发地址。"""

from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from app.core import Principal, bearer, db, principal, engine
from . import application, challenges, channel_admin, contacts, devices
from .contact_schemas import Send, Register, ContactLogin, Confirm, ProviderInput
from .interfaces import transaction_actor

router = APIRouter(tags=["account-security"])
Auth = Annotated[Principal, Depends(principal)]
Writer = Annotated[Principal, Depends(transaction_actor)]
Store = Annotated[Session, Depends(db)]
Transaction = Annotated[Session, Depends(db, scope="function")]
Token = Annotated[HTTPAuthorizationCredentials, Depends(bearer)]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/auth/codes")
def send_code(
    body: Send, request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)
) -> dict[str, Any]:
    uid = ""
    if body.purpose == "bind":
        if not credentials:
            raise HTTPException(401, "请先登录")
        # 身份只取自令牌，随后释放数据库连接再等待网关。
        with Session(engine) as s:
            uid = application.authenticate(s, credentials.credentials).user_id
    return challenges.send(body, client_ip(request), uid)


@router.post("/auth/register", status_code=201)
def register(body: Register, s: Transaction) -> dict[str, Any]:
    return contacts.register(s, body)


@router.post("/auth/contact-login")
def contact_login(body: ContactLogin, request: Request, s: Transaction) -> dict[str, Any]:
    return contacts.login(s, body, client_ip(request))


@router.post("/auth/reset-password")
def reset_password(body: Confirm, s: Transaction) -> dict[str, Any]:
    return contacts.reset(s, body)


@router.get("/auth/contacts")
def list_contacts(actor: Auth, s: Store) -> dict[str, Any]:
    return contacts.list_contacts(s, actor)


@router.post("/auth/contacts")
def add_contact(body: Confirm, actor: Writer, s: Transaction) -> dict[str, Any]:
    return contacts.bind(s, actor, body)


@router.get("/auth/devices")
def list_devices(actor: Auth, s: Store, credentials: Token) -> dict[str, Any]:
    return devices.listing(s, actor, credentials.credentials)


@router.post("/auth/devices/{device_id}/revoke")
def revoke_device(device_id: str, actor: Writer, s: Transaction, credentials: Token) -> dict[str, Any]:
    return devices.revoke(s, actor, credentials.credentials, device_id)


@router.post("/auth/logout-current")
def logout_current(actor: Writer, s: Transaction, credentials: Token) -> dict[str, Any]:
    return devices.revoke(s, actor, credentials.credentials)


@router.get("/admin/auth-channels")
def auth_channels(actor: Auth, s: Store) -> dict[str, Any]:
    return channel_admin.list_channels(s, actor)


@router.put("/admin/auth-channels")
def configure_auth_channel(body: ProviderInput, actor: Writer, s: Transaction) -> dict[str, Any]:
    channel_admin.require_operator(actor)
    contacts.confirm_password(s, actor, body.password)
    return channel_admin.save(s, actor, body)
