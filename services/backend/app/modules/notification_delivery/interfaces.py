"""认证设备控制与自报回执；无匿名供应商回调、无任意通知外发入口。"""

from typing import Annotated, Any
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.model_admin.vault import cipher, VaultUnavailable
from app.modules.workspace.domain import WorkspaceError
from . import dto
from .application import Notifications
from .domain import DeliveryError
from .public import service

router = APIRouter(tags=["notification-delivery"])


def dependency(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Notifications:
    return service(session, actor)


Service = Annotated[Notifications, Depends(dependency)]


def invoke(call: Any) -> Any:
    try:
        return {"data": call()}
    except WorkspaceError as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from None
    except DeliveryError as exc:
        messages = {
            "not_found": "设备或投递记录不存在或不可访问",
            "channel_unconfigured": "当前部署尚未配置云推送通道",
            "storage_unavailable": "通知密钥存储尚未就绪，请联系管理员",
            "version_conflict": "设备登记已更新，请刷新后重试",
            "device_limit": "设备登记数量已达上限，请先撤销旧设备",
            "receipt_unavailable": "当前投递尚未发出或已失效，不能提交回执",
            "receipt_limit": "本条投递回执事件已达上限，请保留原事件编号重试",
            "idempotency_conflict": "回执编号已用于其它事件，请重新获取事件状态",
        }
        raise HTTPException(
            exc.status,
            {"code": exc.code, "message": messages.get(exc.code, "通知参数或当前状态不允许此操作")},
        ) from None


@router.get("/notifications/push-capabilities")
def capabilities(service: Service) -> Any:
    try:
        cipher()
        storage_ready = True
    except VaultUnavailable:
        storage_ready = False
    return {
        "data": {
            "registration_ready": storage_ready and bool(service.channels),
            "storage_ready": storage_ready,
            "channel": service.channels[0] if service.channels else "unconfigured",
            "live_enabled": False,
            "receipt_modes": ["received", "opened"],
        }
    }


@router.get("/notifications/devices")
def devices(service: Service) -> Any:
    return invoke(service.devices)


@router.post("/notifications/devices")
def register(body: dto.Registration, service: Service) -> Any:
    return invoke(
        lambda: service.register(
            str(body.installation_id),
            body.platform,
            body.channel,
            body.token.get_secret_value(),
            body.permission,
            body.version,
        )
    )


@router.post("/notifications/devices/{device_id}/revoke")
def revoke(device_id: UUID, body: dto.Version, service: Service) -> Any:
    return invoke(lambda: service.revoke(str(device_id), body.version))


@router.get("/notifications/{notification_id}/deliveries")
def deliveries(notification_id: UUID, service: Service) -> Any:
    return invoke(lambda: service.deliveries(str(notification_id)))


@router.post("/notifications/deliveries/{delivery_id}/receipts")
def receipt(delivery_id: UUID, body: dto.Receipt, service: Service) -> Any:
    return invoke(
        lambda: service.receipt(str(delivery_id), str(body.device_id), str(body.event_id), body.state)
    )
