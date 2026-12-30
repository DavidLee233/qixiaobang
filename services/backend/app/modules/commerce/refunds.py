"""沙盒逐笔退款子账。只由持有账户、订单行锁的验单用例写入，绝不自行提交。

查询按订单及所有者关联，历史交易没有逐笔数据时仍遵循旧整退语义。金额只取
单笔事实表，渠道记录仅用于核对，不能把重复通知或整单最终状态再加一次。
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.providers.adapters.sandbox_payment import Channel, SandboxReceipt
from .domain import CommerceError
from .models import Order, PaymentEvent, PaymentRefund, RefundDelivery


def record_refund(
    session: Session, order: Order, receipt: SandboxReceipt, channel: Channel, new_event: bool
) -> None:
    """先核事件语义，再核退款号。包括 RLS 隐藏的全局冲突都必须失败，不能误报成功。

    同一事件既不能从旧整退改成逐笔，也不能换退款号。已退满后只允许旧退款
    补齐渠道或重放；新金额随外层事务一并回滚，不留占号或半条凭证。
    """
    scope = dict(order_id=order.id, tenant_id=order.tenant_id, owner_id=order.owner_id)
    if not new_event:
        existing = session.scalar(
            select(RefundDelivery.refund_id).filter_by(**scope, event_id=receipt.event_id)
        )
        if existing != receipt.refund_id:
            raise CommerceError("PAYMENT_CONFLICT")
    if receipt.refund_id is None:
        return

    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    created = session.scalar(
        insert(PaymentRefund)
        .values(**scope, refund_id=receipt.refund_id, amount_minor=receipt.refund_minor)
        .on_conflict_do_nothing()
        .returning(PaymentRefund.refund_id)
    )
    if created is None:
        amount = session.scalar(
            select(PaymentRefund.amount_minor).filter_by(**scope, refund_id=receipt.refund_id)
        )
        if amount is None or amount != receipt.refund_minor:
            raise CommerceError("PAYMENT_CONFLICT")
    elif order.state == "refunded":
        raise CommerceError("PAYMENT_REFUND_EXCEEDED")

    session.execute(
        insert(RefundDelivery)
        .values(**scope, event_id=receipt.event_id, channel=channel, refund_id=receipt.refund_id)
        .on_conflict_do_nothing()
    )


def payment_facts(session: Session, order: Order) -> tuple[set[str], int]:
    """在锁内读回本次写入和历史事实，校验累计上限。未关联逐笔的退款才是整退。

    签名逐笔凭证同样证明原支付；若先收到部分退款，可按原付款日建一次计划。
    退满或撤权优先，避免晚到的支付通知复活已经停止的计划。
    """
    scope = dict(order_id=order.id, tenant_id=order.tenant_id, owner_id=order.owner_id)
    incremental = (
        select(RefundDelivery.event_id)
        .filter_by(**scope)
        .where(RefundDelivery.event_id == PaymentEvent.event_id)
        .exists()
    )
    facts = set(
        session.scalars(select(PaymentEvent.status).filter_by(**scope).where(~incremental).distinct())
    )
    total = int(session.scalar(select(func.sum(PaymentRefund.amount_minor)).filter_by(**scope)) or 0)
    if total:
        price = order.snapshot["price_minor"]
        if total > price:
            raise CommerceError("PAYMENT_REFUND_EXCEEDED")
        facts.add("paid")
        if total == price:
            facts.add("refunded")
    return facts, total


def _per_order(model: Any, expression: Any) -> Any:
    """相关子查询与外层订单共用单条 SELECT 的快照，显式绑定租户与用户。"""
    return (
        select(expression)
        .where(
            model.order_id == Order.id, model.tenant_id == Order.tenant_id, model.owner_id == Order.owner_id
        )
        .correlate(Order)
        .scalar_subquery()
    )


def refund_sum() -> Any:
    """仅按退款号唯一的事实表求和，避免列表逐单查询或投递表联接放大金额。"""
    return _per_order(PaymentRefund, func.coalesce(func.sum(PaymentRefund.amount_minor), 0))


def refund_counts() -> tuple[Any, Any]:
    """两渠道交集 = 通知去重数 + 对账单去重数 - 并集；不返回渠道标识或外部编号。"""
    delivery = RefundDelivery
    count = func.count(delivery.refund_id.distinct())
    matched = (
        count.filter(delivery.channel == "notify") + count.filter(delivery.channel == "statement") - count
    )
    return _per_order(delivery, count), _per_order(delivery, matched)


def order_amounts(state: str, snapshot: Any, total: int) -> dict[str, int]:
    """列表、详情和汇总共用相同整数分口径。撤权不抹去已退金额，整退覆盖增量。"""
    if not isinstance(snapshot, dict):
        raise CommerceError("INVALID_ORDER_SNAPSHOT")
    if snapshot.get("currency") != "CNY":
        raise CommerceError("UNSUPPORTED_ORDER_CURRENCY")
    price = snapshot.get("price_minor")
    if type(price) is not int or price < 0:
        raise CommerceError("INVALID_ORDER_SNAPSHOT")
    paid = price if state in ("paid", "partially_refunded", "revoked", "refunded") else 0
    if total > paid or (state == "partially_refunded" and not 0 < total < paid):
        raise CommerceError("PAYMENT_AUDIT_MISSING")
    refunded = price if state == "refunded" else total
    return {"paid_minor": paid, "refunded_minor": refunded, "net_minor": paid - refunded}
