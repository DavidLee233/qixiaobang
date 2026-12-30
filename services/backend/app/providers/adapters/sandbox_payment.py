"""纯离线沙盒的签名凭证适配器。无 HTTP 客户端、扣款方法或真实厂商回退。

签名覆盖渠道、投递秒数和原始字节。允许通知重签重投，但付款时刻和事件 ID
不因重试变化；是否已处理由商业模块的持久唯一约束判断，不靠进程内缓存。
"""

import hmac
import json
import re
import time
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_BYTES = 4096
Channel = Literal["notify", "statement"]


def _receipt_schema(schema: dict[str, Any]) -> None:
    """OpenAPI 对齐线上的“省略或成对提供”，避免客户端生成显式空字段。"""
    fields = schema["properties"]
    fields["refund_id"] = {"type": "string", "format": "uuid", "description": "逐笔退款唯一号，小写规范 UUID"}
    fields["refund_minor"] = {
        "type": "integer",
        "minimum": 1,
        "maximum": 10**12,
        "description": "本笔退回的人民币分，非累计值；amount_minor 仍是原价",
    }
    schema["oneOf"] = [
        {"not": {"anyOf": [{"required": ["refund_id"]}, {"required": ["refund_minor"]}]}},
        {"required": ["refund_id", "refund_minor"], "properties": {"status": {"const": "refunded"}}},
    ]


class SandboxReceipt(BaseModel):
    """每个事件都证明原交易全价；只有签名退款可携带独立的逐笔冲减金额。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, json_schema_extra=_receipt_schema)
    event_id: str
    transaction_id: str
    order_id: str
    tenant_id: str
    owner_id: str
    product_id: str
    product_version: int = Field(gt=0, le=2147483647)
    currency: Literal["CNY"]
    amount_minor: int = Field(gt=0, le=10**12)
    status: Literal["paid", "revoked", "refunded"]
    paid_at: datetime
    # 省略两项才表示旧版整退。禁止把显式 null 或缺字段误读成全额退款。
    refund_id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    refund_minor: int | None = Field(default=None, gt=0, le=10**12, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def validate_refund(self) -> "SandboxReceipt":
        if self.model_fields_set.intersection({"refund_id", "refund_minor"}):
            if (
                self.status != "refunded"
                or self.refund_id is None
                or str(UUID(self.refund_id)) != self.refund_id
                or self.refund_minor is None
            ):
                raise ValueError("invalid refund")
        return self

    @field_validator("event_id", "transaction_id", "order_id", "tenant_id", "owner_id", "product_id")
    @classmethod
    def canonical_id(cls, value: str) -> str:
        if str(UUID(value)) != value:
            raise ValueError("invalid identifier")
        return value

    @field_validator("paid_at", mode="before")
    @classmethod
    def instant(cls, value: Any) -> datetime:
        # 禁止数值时间、缺时区或过高精度，避免重放时数据库对微秒舍入不一致。
        if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)", value
        ):
            raise ValueError("invalid instant")
        return datetime.fromisoformat(value).astimezone(UTC)


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """拒绝重复 JSON 字段，防止签发方与接收方采用不同的首值/末值。"""
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate field")
    return values


def verify(channel: Channel, timestamp: str, signature: str, body: bytes, secret: bytes) -> SandboxReceipt:
    """先认证再解析；不把原文、签名或验证器异常传给日志和客户端。"""
    if (
        len(secret) < 32
        or channel not in ("notify", "statement")
        or len(body) > MAX_BYTES
        or not re.fullmatch("[0-9]{10}", timestamp)
        or abs(int(time.time()) - int(timestamp)) > 300
        or not re.fullmatch("[0-9a-f]{64}", signature)
    ):
        raise PermissionError
    expected = hmac.digest(secret, f"{channel}.{timestamp}.".encode("ascii") + body, "sha256").hex()
    if not hmac.compare_digest(expected, signature):
        raise PermissionError
    try:
        return SandboxReceipt.model_validate(
            json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
        )
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("invalid receipt") from None
