"""商业模块的周期权益用例；无支付回调、外部 IO 或 HTTP 发放后门。

维护命令明确沙盒环境、目标主体、原因和执行人。所有写入与既有账户锁、
只追加 Operation/流水共享外层事务，失败整体回滚，不产生半个周期。
月度额度到期不滚存、不清零历史已消费或预留事实，也不回收永久文件容量。
验单用例只复用建计划的内部动作；支付起算日来自已核验原交易，不取重放时间。
"""

import calendar
from datetime import datetime
from typing import Any

from sqlalchemy import select

from .application import Commerce, record
from .config import sandbox_enabled
from .domain import CommerceError, aware, now, positive
from .models import Account, Batch, EntitlementPlan, Subscription, Operation


def boundary(start: datetime, months: int) -> datetime:
    """按原始开始日平移自然月，统一 UTC；1月31日→2月底→3月31日。"""
    start = aware(start)
    month = start.year * 12 + start.month - 1 + months
    year, zero_month = divmod(month, 12)
    day = min(start.day, calendar.monthrange(year, zero_month + 1)[1])
    return start.replace(year=year, month=zero_month + 1, day=day)


class Entitlements:
    def __init__(self, commerce: Commerce):
        self.commerce = commerce

    def create(self, key: str, points: int, months: int, *, reason: str, executor: str) -> dict[str, Any]:
        """创建从当前服务端时间开始的沙盒周期，不接受客户端自选起止或付费状态。

        先持久化订阅及计划再同事务发第一期。幂等输入含执行人/原因，换输入重放
        明确冲突。仅服务器维护 CLI 可调用，不因企业管理员身份暴露 HTTP 发放。
        """
        if not sandbox_enabled():
            raise CommerceError("SANDBOX_DISABLED", 403)
        positive(points)
        if type(months) is not int or not 1 <= months <= 12 or not reason.strip() or not executor.strip():
            raise CommerceError("INVALID_ENTITLEMENT_PLAN", 422)
        svc = self.commerce

        def action(_account: Account) -> dict[str, Any]:
            return self.start_plan(points, months, now(), "sandbox_cycle")

        result = svc._run(
            key,
            "sandbox_cycle_plan",
            {"points": points, "months": months, "reason": reason, "executor": executor},
            action,
            reason=reason,
            executor=executor,
            claim_rewards=False,
        )
        self.advance()
        return result

    def start_plan(self, points: int, months: int, start: datetime, source: str) -> dict[str, Any]:
        """调用方已持有账户锁并分配幂等键；计划与订阅必须同事务入库。"""
        svc = self.commerce
        subscription = Subscription(
            tenant_id=svc.actor.tenant_id,
            owner_id=svc.actor.user_id,
            source=source,
            expires_at=boundary(start, months),
        )
        svc.s.add(subscription)
        svc.s.flush()
        plan = EntitlementPlan(
            tenant_id=svc.actor.tenant_id,
            owner_id=svc.actor.user_id,
            subscription_id=subscription.id,
            points_per_cycle=points,
            months=months,
            starts_at=start,
        )
        svc.s.add(plan)
        svc.s.flush()
        return {"id": plan.id, "subscription_id": subscription.id, "sandbox": True}

    def revoke(self, plan_id: str, key: str) -> dict[str, int]:
        """仅终止该笔交易的计划和批次，不可按来源批量清除用户所有月度权益。

        逐期依据不可变 Operation 定位真实发放（最多 12 条）。只提前截止尚未
        到期的额度，不改历史消费、其他计划或永久容量；仍在执行的预留允许按
        原单结算，未用部分释放后仍在过期批次，不会成为新的可用额。
        任何缺失的发放证据都中止整笔退款，避免出现只改账单不回收的半成品。
        """
        svc = self.commerce
        plan = svc._owned(EntitlementPlan, plan_id)
        subscription = svc._owned(Subscription, plan.subscription_id)
        at = now()
        subscription.expires_at = min(aware(subscription.expires_at), at)
        plan.status = "cancelled"
        revoked = reserved = 0
        for cycle in range(plan.next_cycle):
            op = svc.s.get(Operation, (svc.actor.tenant_id, svc.actor.user_id, f"cycle:{plan.id}:{cycle}"))
            if op is None or op.command != "sandbox_cycle":
                raise CommerceError("PAYMENT_AUDIT_MISSING")
            if op.result.get("status") == "skipped_expired":
                continue
            if op.result.get("status") != "issued" or not op.result.get("batch_id"):
                raise CommerceError("PAYMENT_AUDIT_MISSING")
            batch = svc._owned(Batch, op.result["batch_id"])
            if batch.source != "sandbox_cycle" or batch.expires_at is None:
                raise CommerceError("PAYMENT_AUDIT_MISSING")
            if aware(batch.expires_at) > at:
                batch.expires_at = at
                revoked += batch.available
                reserved += batch.reserved
        if revoked:
            svc._ledger(key, "revoke", revoked, "sandbox_payment", plan.id)
        return {"revoked_points": revoked, "reserved_at_reversal": reserved}

    def advance(self, plan_id: str | None = None) -> int:
        """维护/余额读取推进已到周期；不补发已过期额度，不影响普通授权和推荐。

        每人至多 12 期/计划，按到期顺序逐计划推进；恢复后跨过的周期只记 skipped
        审计。当期生成 expires_at 批次；重复运行读 next_cycle 和业务唯一键不多发。
        默认沙盒关闭直接无操作，绝不把旧测试计划变成正式权益。
        """
        if not sandbox_enabled():
            return 0
        svc = self.commerce
        svc._account()
        at = now()
        query = select(EntitlementPlan).where(
            *svc._scope(EntitlementPlan), EntitlementPlan.status == "active"
        )
        if plan_id is not None:
            query = query.where(EntitlementPlan.id == plan_id)
        # 补单可能已由其他连接或定时维护完成。锁后刷新游标，不能拿旧 next_cycle
        # 重放已经发过的周期，把旧幂等回执误计为本轮发放，或把游标写回旧位置。
        plans = list(
            svc.s.scalars(
                query.order_by(EntitlementPlan.id).with_for_update().execution_options(populate_existing=True)
            )
        )
        issued = 0
        for plan in plans:
            while plan.next_cycle < plan.months and boundary(plan.starts_at, plan.next_cycle) <= at:
                cycle = plan.next_cycle
                end = boundary(plan.starts_at, cycle + 1)
                key = f"cycle:{plan.id}:{cycle}"

                def action(_account: Account) -> dict[str, Any]:
                    if end <= at:
                        return {"status": "skipped_expired", "points": 0, "cycle": cycle}
                    batch = Batch(
                        tenant_id=svc.actor.tenant_id,
                        owner_id=svc.actor.user_id,
                        source="sandbox_cycle",
                        total=plan.points_per_cycle,
                        available=plan.points_per_cycle,
                        expires_at=end,
                    )
                    svc.s.add(batch)
                    svc.s.flush()
                    svc._ledger(key, "grant", plan.points_per_cycle, "sandbox_cycle", batch.id)
                    return {
                        "status": "issued",
                        "points": plan.points_per_cycle,
                        "cycle": cycle,
                        "batch_id": batch.id,
                    }

                result = svc._run(
                    key,
                    "sandbox_cycle",
                    {
                        "id": plan.id,
                        "cycle": cycle,
                        "points": plan.points_per_cycle,
                        "expires_at": end.isoformat(),
                    },
                    action,
                    executor="entitlement-scheduler",
                    reason="sandbox monthly cycle",
                    reap=False,
                    claim_rewards=False,
                )
                issued += int(result["status"] == "issued")
                plan.next_cycle += 1
            if plan.next_cycle == plan.months and boundary(plan.starts_at, plan.months) <= at:
                plan.status = "completed"
        svc.s.flush()
        return issued

    def listing(self, offset: int = 0, limit: int = 50) -> list[dict[str, Any]]:
        """本人只读方案摘要；不通过 GET 发放或暴露内部幂等键、凭据。"""
        svc = self.commerce
        return [
            record(plan, "id subscription_id points_per_cycle months next_cycle starts_at status")
            | {"sandbox": True, "expires_at": aware(end).isoformat()}
            for plan, end in svc.s.execute(
                select(EntitlementPlan, Subscription.expires_at)
                .join(Subscription, Subscription.id == EntitlementPlan.subscription_id)
                .where(*svc._scope(EntitlementPlan), *svc._scope(Subscription))
                .order_by(EntitlementPlan.created_at.desc(), EntitlementPlan.id)
                .offset(offset)
                .limit(limit)
            )
        ]
