"""HTTP 入口：只负责 DTO、身份、传输限制与稳定业务错误转换。

账本结算不能信任普通客户端上报 actual；预算 HTTP 仅显式沙盒管理员可调，
生产工作流必须在受信任服务内部调用 Commerce 用例。文件永不返回永久直链。
"""

from collections.abc import Iterator
from typing import Annotated, Callable, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime
from sqlalchemy.orm import Session

from app.core import Principal, db, principal
from app.providers.adapters.sandbox_payment import Channel, MAX_BYTES, SandboxReceipt, verify
from .payments import Payments, receive_verified
from .application import CHUNK_BYTES, Commerce
from .domain import CommerceError
from .config import sandbox_enabled, receipt_secret
from .storage import FileStore

router = APIRouter(tags=["commerce"])


class DTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReserveInput(DTO):
    amount: int = Field(gt=0, le=2**60)


class SettleInput(DTO):
    actual: int = Field(ge=0, le=2**60)


class ExpansionInput(DTO):
    units: int = Field(ge=1, le=16)


class OrderInput(DTO):
    product_id: str = Field(min_length=1, max_length=36)


class RestoreInput(DTO):
    confirmed: bool = Field(description="用户确认按服务端已验单事实恢复，不提交支付结果")


class ReferralInput(DTO):
    code: str = Field(min_length=1, max_length=36)


class UploadInput(DTO):
    name: str = Field(min_length=1, max_length=255)
    purpose: str = Field(pattern="^(avatar|audio|document)$")
    size_bytes: int = Field(gt=0, le=10 * 1024 * 1024)


def service(
    session: Annotated[Session, Depends(db)],
    actor: Annotated[Principal, Depends(principal)],
    request: Request,
) -> Commerce:
    return Commerce(session, actor, getattr(request.state, "request_id", str(uuid4())))


Service = Annotated[Commerce, Depends(service)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100)]


@router.get("/commerce/entitlement-plans", operation_id="listEntitlementPlans")
def entitlement_plans(
    svc: Service, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)
) -> dict[str, Any]:
    """仅返回本人周期摘要；普通客户端不能创建、发放或改变方案。"""
    from .entitlements import Entitlements

    return {"data": Entitlements(svc).listing(offset, limit)}


def call(action: Callable[..., Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
    """业务失败抛 HTTPException，shared db 会回滚，避免半完成交易提交。"""
    try:
        return {"data": action(*args, **kwargs)}
    except CommerceError as error:
        raise HTTPException(error.status, {"code": error.code}) from error


def sandbox_admin(svc: Service) -> None:
    if not sandbox_enabled() or svc.actor.role != "admin":
        raise HTTPException(403, {"code": "SANDBOX_ADMIN_REQUIRED"})


def filters(
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    kind: str | None = Query(None, max_length=40),
    source: str | None = Query(None, max_length=40),
    since: AwareDatetime | None = None,
    until: AwareDatetime | None = None,
) -> dict[str, Any]:
    if since and until and since >= until:
        raise HTTPException(422, {"code": "INVALID_TIME_RANGE"})
    return {"offset": offset, "limit": limit, "kind": kind, "source": source, "since": since, "until": until}


Filters = Annotated[dict[str, Any], Depends(filters)]


class PaymentView(DTO):
    """本人只读支付投影。跨渠道核对统计不返回外部交易号、退款号或签名。"""

    order_id: str
    state: str
    sandbox: Literal[True]
    verified: bool
    needs_reconciliation: bool
    paid_at: str | None
    paid_minor: int = Field(ge=0)
    refunded_minor: int = Field(ge=0)
    net_minor: int = Field(ge=0)
    refund_count: int = Field(ge=0, description="唯一逐笔退款数，不含旧式整退")
    matched_refund_count: int = Field(ge=0, description="通知和对账单均核验一致的逐笔退款数")


class PaymentViewResponse(DTO):
    data: PaymentView


class BillingSummary(DTO):
    """整数分的全量订单摘要；独立于分页列表，不代表已接通支付工作流。"""

    currency: Literal["CNY"]
    paid_total_minor: int = Field(ge=0)
    refunded_total_minor: int = Field(ge=0)
    net_total_minor: int = Field(ge=0)
    order_count: int = Field(ge=0)


class BillingSummaryResponse(DTO):
    data: BillingSummary


@router.get("/commerce/billing-summary", response_model=BillingSummaryResponse)
def billing_summary(
    svc: Service,
    kind: str | None = Query(None, max_length=40),
    source: str | None = Query(None, max_length=40),
    since: AwareDatetime | None = None,
    until: AwareDatetime | None = None,
) -> dict[str, Any]:
    """无参数读取全部本人订单；仅传入状态/下单时间过滤，不接受分页上限。

    source 空值兼容“全部”，非空由用例明确拒绝；不复用带分页的 Filters。
    AwareDatetime 在 HTTP 边界拒绝缺失时区，区间关系在用例统一验证。
    """
    return call(svc.billing_summary, kind=kind, source=source, since=since, until=until)


@router.get("/commerce/summary")
def summary(svc: Service) -> dict[str, Any]:
    return call(svc.summary)


@router.get("/commerce/products")
def products(svc: Service) -> dict[str, Any]:
    return call(svc.products)


@router.post("/commerce/orders")
def order(body: OrderInput, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.order, key, body.product_id)


@router.get("/commerce/orders")
def orders(svc: Service, query: Filters) -> dict[str, Any]:
    return call(svc.list_orders, **query)


async def verified_receipt(
    request: Request,
    channel: Channel,
    timestamp: Annotated[str, Header(alias="X-Payment-Timestamp")],
    signature: Annotated[str, Header(alias="X-Payment-Signature")],
) -> SandboxReceipt:
    """回调不用 App 登录令牌；先限流量、校验渠道签名和投递时间再建立账务上下文。"""
    secret = receipt_secret()
    if secret is None:
        raise HTTPException(403, {"code": "SANDBOX_DISABLED"})
    if any(
        len(request.headers.getlist(name)) != 1 for name in ("x-payment-timestamp", "x-payment-signature")
    ):
        raise HTTPException(401, {"code": "INVALID_PAYMENT_SIGNATURE"})
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, {"code": "PAYMENT_BODY_TOO_LARGE"})
        body.extend(chunk)
    try:
        return verify(channel, timestamp, signature, bytes(body), secret)
    except PermissionError:
        raise HTTPException(401, {"code": "INVALID_PAYMENT_SIGNATURE"}) from None
    except ValueError:
        raise HTTPException(422, {"code": "INVALID_PAYMENT_RECEIPT"}) from None


@router.post(
    "/commerce/payment-hooks/sandbox/{channel}",
    operation_id="receiveSandboxPayment",
    response_model=PaymentViewResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": SandboxReceipt.model_json_schema()}},
        }
    },
)
def sandbox_payment(
    request: Request,
    channel: Channel,
    receipt: Annotated[SandboxReceipt, Depends(verified_receipt)],
    session: Annotated[Session, Depends(db)],
) -> dict[str, Any]:
    """只接收独立沙盒签发的通知或对账单。签名覆盖原始报文字节，不能改写 JSON。"""
    return call(
        receive_verified, session, receipt, channel, getattr(request.state, "request_id", str(uuid4()))
    )


@router.get(
    "/commerce/orders/{order_id}/payment", operation_id="getOrderPayment", response_model=PaymentViewResponse
)
def payment_status(order_id: str, svc: Service) -> dict[str, Any]:
    return call(Payments(svc).inspect, order_id)


@router.post(
    "/commerce/orders/{order_id}/restore",
    operation_id="restoreOrderPayment",
    response_model=PaymentViewResponse,
)
def restore_payment(order_id: str, body: RestoreInput, svc: Service) -> dict[str, Any]:
    if not body.confirmed:
        raise HTTPException(422, {"code": "CONFIRMATION_REQUIRED"})
    return call(Payments(svc).restore, order_id)


@router.get("/commerce/subscriptions")
def subscriptions(svc: Service, query: Filters) -> dict[str, Any]:
    return call(svc.list_subscriptions, **query)


@router.get("/commerce/batches")
def batches(svc: Service, query: Filters) -> dict[str, Any]:
    return call(svc.list_batches, **query)


@router.get("/commerce/ledger")
def ledger(svc: Service, query: Filters) -> dict[str, Any]:
    return call(svc.list_ledger, **query)


@router.post("/commerce/budgets", dependencies=[Depends(sandbox_admin)])
def reserve(body: ReserveInput, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.reserve, key, body.amount)


@router.post("/commerce/budgets/{identifier}/settle", dependencies=[Depends(sandbox_admin)])
def settle(identifier: str, body: SettleInput, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.settle, key, identifier, body.actual)


@router.post("/commerce/budgets/{identifier}/release", dependencies=[Depends(sandbox_admin)])
def release(identifier: str, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.settle, key, identifier, 0, release=True)


@router.post("/commerce/expansions")
def expand(body: ExpansionInput, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.expand, key, body.units)


@router.get("/commerce/referrals")
def referrals(svc: Service) -> dict[str, Any]:
    return call(svc.referrals)


@router.post("/commerce/referrals/bind")
def bind(body: ReferralInput, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.bind, key, body.code)


@router.post("/files/uploads")
def upload(body: UploadInput, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.upload, key, body.name, body.purpose, body.size_bytes)


@router.get("/files")
def files(svc: Service, query: Filters) -> dict[str, Any]:
    return call(svc.list_files, **query)


@router.get("/files/{identifier}/upload")
def chunks(identifier: str, svc: Service) -> dict[str, Any]:
    return call(svc.chunks, identifier)


@router.put("/files/{identifier}/chunks/{index}")
async def put_chunk(identifier: str, index: int, request: Request, svc: Service) -> dict[str, Any]:
    # 不依赖 Content-Length：逐段限制实际流量，禁止 chunked 请求绕过内存上限。
    # 在读取请求体前先验证所有权，未知文件不消耗大块上传资源。
    call(svc.chunks, identifier)
    content = bytearray()
    async for part in request.stream():
        if len(content) + len(part) > CHUNK_BYTES:
            raise HTTPException(413, {"code": "CHUNK_TOO_LARGE"})
        content.extend(part)
    return call(svc.put_chunk, identifier, index, bytes(content))


@router.post("/files/{identifier}/confirm")
def confirm(identifier: str, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.confirm, key, identifier)


@router.get("/files/{identifier}/download")
def download(identifier: str, svc: Service) -> StreamingResponse:
    keys = call(svc.download, identifier)["data"]
    store = FileStore(svc.actor.tenant_id, svc.actor.user_id)

    def stream() -> Iterator[bytes]:
        # FastAPI request-scope yield db 在 StreamingResponse 完成后退出，账户锁保护
        # 流生命周期，cleanup 无法并发删分片。每次内存最多一片，客户端断开释放锁。
        for key in keys:
            yield store.read(key)

    return StreamingResponse(
        stream(),
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "attachment",
        },
    )


@router.delete("/files/{identifier}")
def remove(identifier: str, svc: Service, key: Key) -> dict[str, Any]:
    return call(svc.remove, key, identifier)
