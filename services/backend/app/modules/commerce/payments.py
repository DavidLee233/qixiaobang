"""沙盒验单与对账用例。禁止从普通下单请求或 App 自报状态开通权益。

验证适配器先在事务外完成签名、时效与协议解析；本层只在同一请求事务内
按账户→订单→凭证→权益计划/批次锁序推进，不做外部 IO，不自行提交。
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core import Principal
from app.providers.adapters.sandbox_payment import Channel, SandboxReceipt
from app.providers.common import ProviderError
from app.providers.operations import PaymentRequest, PaymentResult
from .application import Commerce
from .config import sandbox_enabled
from .domain import CommerceError, aware, now
from .entitlements import Entitlements
from .models import Account, Operation, Order, PaymentEvent, PaymentReceipt
from .refunds import order_amounts, payment_facts, record_refund, refund_counts, refund_sum


def receive_verified(
    session: Session, receipt: SandboxReceipt, channel: Channel, request_id: str
) -> dict[str, Any]:
    """仅限验签后使用。主体来自签名字段，并须匹配真实订单，不借用来访者角色。

    与历史账务核对一样，只处理已成立订单，不调用用户私有资料接口、领取奖励
    或发起新购买。事务结束时 PostgreSQL 自动清除局部作用域。
    """
    if not sandbox_enabled():
        raise CommerceError("SANDBOX_DISABLED", 403)
    actor = Principal(receipt.owner_id, receipt.tenant_id, "member")
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text(
                "SELECT set_config('qxb.tenant',:tenant,true), "
                "set_config('qxb.user',:owner,true), set_config('qxb.role','member',true)"
            ),
            {"tenant": actor.tenant_id, "owner": actor.user_id},
        )
    return Payments(Commerce(session, actor, request_id)).accept(receipt, channel)


def _match(order: Order, receipt: SandboxReceipt) -> None:
    """绝不重新查询现价。按下单时冻结的商品和本人绑定校验整数分、币种与版本。

    旧订单无明确周期，免费商品不接受付款，部分退款不能伪装为全额冲账。
    """
    snap = order.snapshot
    if (
        not isinstance(snap, dict)
        or snap.get("sandbox") is not True
        or snap.get("id") != order.product_id
        or order.product_id != receipt.product_id
        or order.tenant_id != receipt.tenant_id
        or order.owner_id != receipt.owner_id
        or type(snap.get("version")) is not int
        or snap["version"] != receipt.product_version
        or type(snap.get("months")) is not int
        or snap["months"] not in (1, 12)
        or type(snap.get("price_minor")) is not int
        or snap.get("currency") != "CNY"
        or type(snap.get("points")) is not int
        or not 0 < snap["points"] <= 2**60
        or not aware(order.created_at) <= receipt.paid_at <= now()
    ):
        raise CommerceError("PAYMENT_MISMATCH")
    try:
        expected = PaymentRequest(
            UUID(order.id),
            UUID(order.owner_id),
            snap["price_minor"],
            snap["currency"],
            UUID(order.id),
        )
        result = PaymentResult(
            UUID(receipt.order_id),
            "paid" if receipt.status == "revoked" else receipt.status,
            receipt.amount_minor,
            receipt.currency,
            receipt.transaction_id,
        )
        result.validate_for(expected)
    except (ProviderError, ValueError, TypeError):
        raise CommerceError("PAYMENT_MISMATCH") from None


class Payments:
    def __init__(self, commerce: Commerce):
        self.svc = commerce

    def accept(self, receipt: SandboxReceipt, channel: Channel) -> dict[str, Any]:
        """唯一冲突不更新旧数据，必须再读本人记录逐一比较，跨户碰撞统一返回冲突。

        先到的对账单可暂存已付事实供补单；退款或撤权不等待下一次扫描，防止
        用户在对账窗口继续消费已失效额度。相同事实换事件号也不能再发一次。
        """
        order = self._locked_order(receipt.order_id)
        _match(order, receipt)
        svc = self.svc
        insert = sqlite_insert if svc.s.get_bind().dialect.name == "sqlite" else pg_insert
        scope = dict(order_id=order.id, tenant_id=order.tenant_id, owner_id=order.owner_id)
        svc.s.execute(
            insert(PaymentReceipt)
            .values(**scope, transaction_id=receipt.transaction_id, paid_at=receipt.paid_at)
            .on_conflict_do_nothing()
        )
        binding = svc.s.scalar(
            select(PaymentReceipt).where(*svc._scope(PaymentReceipt), PaymentReceipt.order_id == order.id)
        )
        if (
            not binding
            or binding.transaction_id != receipt.transaction_id
            or aware(binding.paid_at) != receipt.paid_at
        ):
            raise CommerceError("PAYMENT_CONFLICT")
        new_event = svc.s.scalar(
            insert(PaymentEvent)
            .values(**scope, event_id=receipt.event_id, status=receipt.status, channel=channel)
            .on_conflict_do_nothing()
            .returning(PaymentEvent.event_id)
        )
        event = svc.s.scalar(
            select(PaymentEvent).where(*svc._scope(PaymentEvent), PaymentEvent.event_id == receipt.event_id)
        )
        if not event or event.order_id != order.id or event.status != receipt.status:
            raise CommerceError("PAYMENT_CONFLICT")
        if receipt.status == "refunded":
            record_refund(svc.s, order, receipt, channel, new_event is not None)
        if channel == "notify" or receipt.status != "paid":
            self._apply(order, binding)
        return self.inspect(order.id)

    def _locked_order(self, order_id: str) -> Order:
        if not sandbox_enabled():
            raise CommerceError("SANDBOX_DISABLED", 403)
        svc = self.svc
        svc._account()
        order = svc.s.scalar(
            select(Order)
            .where(*svc._scope(Order), Order.id == order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if order is None:
            raise CommerceError("NOT_FOUND", 404)
        return order

    def _audit(self, order: Order, state: str) -> dict[str, Any] | None:
        row = self.svc.s.get(Operation, (order.tenant_id, order.owner_id, f"payment:{order.id}:{state}"))
        if row is not None and row.command != "sandbox_payment":
            raise CommerceError("PAYMENT_AUDIT_MISSING")
        return row.result if row else None

    def _apply(self, order: Order, binding: PaymentReceipt) -> None:
        """权益优先级固定：退满 > 撤权 > 到账。部分冲减只改金额及显示状态。

        入账、停止计划、账单状态与只追加操作凭证共享外层事务。计划用原始支付
        时间锚定，补单不延长订阅；跨月只发当期，过期月份仅留审计。
        """
        svc = self.svc
        facts, total = payment_facts(svc.s, order)
        if not facts:
            raise CommerceError("PAYMENT_AUDIT_MISSING")
        target = next(s for s in ("refunded", "revoked", "paid") if s in facts)
        # 部分退款沿用原 paid 操作凭证，否则第二笔会重复发点或找不到应停的计划。
        display = "partially_refunded" if target == "paid" and total else target
        previous = "paid" if order.state == "partially_refunded" else order.state
        if previous == target:
            if not self._audit(order, target):
                raise CommerceError("PAYMENT_AUDIT_MISSING")
            if order.state != display:
                order.state = display
                svc.s.flush()
            return
        if previous != "pending_payment" and (previous not in facts or not self._audit(order, previous)):
            raise CommerceError("PAYMENT_AUDIT_MISSING")
        key = f"payment:{order.id}:{target}"
        entitlements = Entitlements(svc)

        def action(_account: Account) -> dict[str, Any]:
            change: dict[str, Any] = {"from": previous, "state": target}
            if target == "paid":
                snap = order.snapshot
                plan = entitlements.start_plan(
                    snap["points"], snap["months"], aware(binding.paid_at), "sandbox_payment"
                )
                change["plan_id"] = plan["id"]
                entitlements.advance(plan["id"])
            elif previous == "paid":
                grant = self._audit(order, "paid")
                if not grant or not grant.get("plan_id"):
                    raise CommerceError("PAYMENT_AUDIT_MISSING")
                change.update(entitlements.revoke(grant["plan_id"], key))
            order.state = display
            return change

        svc._run(
            key,
            "sandbox_payment",
            {"order": order.id, "state": target},
            action,
            reason="verified sandbox payment",
            executor="payment-reconciler",
            reap=False,
            claim_rewards=False,
        )

    def restore(self, order_id: str) -> dict[str, Any]:
        """本人补单。没有已核验凭证只能返回现状，绝不猜测支付结果或重扣。"""
        order = self._locked_order(order_id)
        svc = self.svc
        binding = svc.s.scalar(
            select(PaymentReceipt).where(*svc._scope(PaymentReceipt), PaymentReceipt.order_id == order.id)
        )
        if binding:
            self._apply(order, binding)
            # 重装或跨月恢复也能推进到当期，但绝不重建计划、补发过期月份。
            if order.state in ("paid", "partially_refunded"):
                audit = self._audit(order, "paid")
                if audit:
                    Entitlements(svc).advance(audit["plan_id"])
        return self.inspect(order_id)

    def reconcile_pending(self, limit: int = 32) -> int:
        """维护任务仅扫描本人已验单但仍待支付的订单，分页有界，无第三方查询。"""
        if not sandbox_enabled():
            return 0
        svc = self.svc
        svc._account()
        pending = list(
            svc.s.scalars(
                select(Order.id)
                .join(PaymentReceipt, PaymentReceipt.order_id == Order.id)
                .where(*svc._scope(Order), *svc._scope(PaymentReceipt), Order.state == "pending_payment")
                .order_by(Order.created_at, Order.id)
                .limit(limit)
            )
        )
        for order_id in pending:
            self.restore(order_id)
        return len(pending)

    def inspect(self, order_id: str) -> dict[str, Any]:
        """只读查询使用一条语句的快照；不暴露事件号、签名或外部交易号。"""
        svc = self.svc
        if not sandbox_enabled():
            raise CommerceError("SANDBOX_DISABLED", 403)
        row = svc.s.execute(
            select(Order.state, PaymentReceipt.paid_at, Order.snapshot, refund_sum(), *refund_counts())
            .outerjoin(
                PaymentReceipt,
                (PaymentReceipt.order_id == Order.id)
                & (PaymentReceipt.tenant_id == Order.tenant_id)
                & (PaymentReceipt.owner_id == Order.owner_id),
            )
            .where(*svc._scope(Order), Order.id == order_id)
        ).one_or_none()
        if not row:
            raise CommerceError("NOT_FOUND", 404)
        state, paid_at, snapshot, total, count, matched = row
        return {
            **order_amounts(state, snapshot, int(total)),
            "refund_count": count,
            "matched_refund_count": matched,
            "order_id": order_id,
            "state": state,
            "sandbox": True,
            "verified": paid_at is not None,
            "needs_reconciliation": state == "pending_payment" and paid_at is not None,
            "paid_at": aware(paid_at).isoformat() if paid_at else None,
        }
