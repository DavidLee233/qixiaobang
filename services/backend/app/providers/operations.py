"""推送、支付、设备独立端口；不实施发送/扣款/硬件操作，不改变现有业务开关。"""

from dataclasses import dataclass, field
import re
from typing import Protocol, runtime_checkable
from uuid import UUID

from .common import ObjectRef, check, identifier, integer, sequence


@dataclass(frozen=True, slots=True)
class PushRequest:
    """只传通知 ID 与受控目标引用，通用标题由适配器模板生成，禁止完整敏感正文。"""

    notification_id: UUID
    target_ref: UUID = field(repr=False)
    idempotency_key: UUID

    def __post_init__(self) -> None:
        check(all(isinstance(v, UUID) for v in (self.notification_id, self.target_ref, self.idempotency_key)))


@dataclass(frozen=True, slots=True)
class PushResult:
    """accepted 仅受理；未知送达必须 None，不以受理冒充设备送达。"""

    accepted: bool
    delivered: bool | None = None

    def __post_init__(self) -> None:
        check(type(self.accepted) is bool, result=True)
        check(self.delivered is None or type(self.delivered) is bool, result=True)
        check(self.delivered is not True or self.accepted, result=True)


@runtime_checkable
class PushProvider(Protocol):
    def send(self, request: PushRequest) -> PushResult: ...


@dataclass(frozen=True, slots=True)
class PaymentRequest:
    """金额为整数最小货币单位；账户/商品/订单归属和价格由应用层校验。

    这里只定义意图；幂等键必须与持久订单绑定，未知结果先查询，禁止换通道重扣。
    不接收银行卡/密钥/回调原文，回调验证属于未来真实适配层。
    """

    order_id: UUID
    account_ref: UUID = field(repr=False)
    amount_minor: int
    currency: str
    idempotency_key: UUID

    def __post_init__(self) -> None:
        check(all(isinstance(v, UUID) for v in (self.order_id, self.account_ref, self.idempotency_key)))
        integer(self.amount_minor, 1, 10**12)
        check(isinstance(self.currency, str) and re.fullmatch(r"[A-Z]{3}", self.currency) is not None)


@dataclass(frozen=True, slots=True)
class PaymentResult:
    order_id: UUID
    state: str
    amount_minor: int
    currency: str
    transaction_ref: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        check(isinstance(self.order_id, UUID), result=True)
        check(
            isinstance(self.state, str)
            and self.state in {"pending", "paid", "failed", "cancelled", "refunded", "unknown"},
            result=True,
        )
        integer(self.amount_minor, 1, 10**12, result=True)
        check(
            isinstance(self.currency, str) and re.fullmatch(r"[A-Z]{3}", self.currency) is not None,
            result=True,
        )
        if self.transaction_ref is not None:
            identifier(self.transaction_ref)
        check(self.state not in {"paid", "refunded"} or self.transaction_ref is not None, result=True)

    def validate_for(self, request: PaymentRequest) -> None:
        """入账前逐项比较，不因供应商返回 paid 就直接授予权益。"""
        check(
            (self.order_id, self.amount_minor, self.currency)
            == (request.order_id, request.amount_minor, request.currency),
            result=True,
        )


@runtime_checkable
class PaymentProvider(Protocol):
    def create(self, request: PaymentRequest) -> PaymentResult: ...
    def query(self, order_id: UUID) -> PaymentResult: ...


@dataclass(frozen=True, slots=True)
class DeviceRequest:
    """只允许已授权设备引用，绑定证明由未来适配器从受控凭据仓取回。"""

    device_ref: UUID = field(repr=False)
    owner_ref: UUID = field(repr=False)
    idempotency_key: UUID

    def __post_init__(self) -> None:
        check(all(isinstance(v, UUID) for v in (self.device_ref, self.owner_ref, self.idempotency_key)))


@dataclass(frozen=True, slots=True)
class DeviceResult:
    device_ref: UUID = field(repr=False)
    state: str
    audio_objects: tuple[ObjectRef, ...] = ()

    def __post_init__(self) -> None:
        check(isinstance(self.device_ref, UUID), result=True)
        check(
            isinstance(self.state, str) and self.state in {"bound", "unbound", "offline", "ready", "unknown"},
            result=True,
        )
        sequence(self.audio_objects, ObjectRef, 128, empty=True)
        check(all(o.media_type.startswith("audio/") for o in self.audio_objects), result=True)

    def validate_for(self, request: DeviceRequest) -> None:
        check(self.device_ref == request.device_ref, result=True)


@runtime_checkable
class DeviceProvider(Protocol):
    """硬件绑定、解绑、状态和导入分责；返回受控对象不表示已完成 ASR。"""

    def bind(self, request: DeviceRequest) -> DeviceResult: ...
    def unbind(self, request: DeviceRequest) -> DeviceResult: ...
    def status(self, request: DeviceRequest) -> DeviceResult: ...
    def import_audio(self, request: DeviceRequest) -> DeviceResult: ...
