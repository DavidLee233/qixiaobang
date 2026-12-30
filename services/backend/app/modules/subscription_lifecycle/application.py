"""订阅生命周期用例：计划不可变、每月有界追赶、同事务发放与回执。

调用者负责事务。全部变更先通过绑定本人/当前事务的本地账本端口锁账户，再锁
订阅；不调用支付、不自动续订、不直接修改 commerce 私表或已经发放的余额。
到期只停止权益/后续发放；批次按自己的期限失效，held 用量留给原结算链路。
"""

from datetime import datetime
from uuid import uuid4

from .domain import CycleGrant, Plan, audit_text, digest, request_key, require, utc
from .ports import CycleCredits, Row, Store


class Lifecycle:
    def __init__(self, store: Store, credits: CycleCredits | None, *, sandbox: bool):
        self.store, self.credits, self.sandbox = store, credits, sandbox

    def guard(self) -> CycleCredits:
        """禁止未配置端口时产生半个计划；端口必须参加同一作用域及数据库事务。"""
        require(self.sandbox, "SANDBOX_DISABLED", 403)
        require(self.credits is not None, "CYCLE_CREDITS_NOT_CONFIGURED", 503)
        assert self.credits is not None
        require(
            self.credits.scope == self.store.scope and self.credits.transaction is self.store.transaction,
            "CYCLE_CREDITS_CONTEXT_MISMATCH",
            409,
        )
        self.credits.guard_owner()
        return self.credits

    @staticmethod
    def view(row: Row) -> Row:
        """仅输出计划与状态，不输出内部请求指纹、审计执行人和取消幂等内容。"""
        keys = ("id", "state", "version", "starts_at", "ends_at", "months", "monthly_points", "next_due_at")
        return {key: row[key].isoformat() if isinstance(row[key], datetime) else row[key] for key in keys}

    def enroll(self, key: str, plan: Plan, *, at: datetime, executor: str, reason: str) -> Row:
        """受信任维护登记沙盒计划，绝不把待支付订单转换为已付款。

        同键同输入重放最初回执（即使后来已到期/取消）；同键变更计划或审计拒绝。
        不在登记时自动给永久额度；到期前的周期由 process_due/reconcile 原子发放。
        """
        request_key(key)
        audit_text(executor, 100)
        audit_text(reason, 500)
        at = utc(at)
        self.guard()
        values: Row = {
            "id": str(uuid4()),
            "starts_at": plan.starts_at,
            "ends_at": plan.ends_at,
            "months": plan.months,
            "monthly_points": plan.monthly_points,
            "state": "scheduled",
            "version": 1,
            "next_due_at": plan.starts_at,
            "created_at": at,
            "executor": executor,
            "reason": reason,
        }
        payload = {
            "starts_at": plan.starts_at.isoformat(),
            "months": plan.months,
            "monthly_points": plan.monthly_points,
            "executor": executor,
            "reason": reason,
        }
        return self.store.enroll(key, digest(payload), values, self.view(values))

    def get(self, subscription_id: str) -> Row:
        require(self.sandbox, "SANDBOX_DISABLED", 403)
        return self.view(self.store.get(subscription_id))

    def reconcile(self, subscription_id: str, *, at: datetime) -> Row:
        """处理至指定服务器时间，最多 12 周期，不补发已过期额度，不回溯重开终态。

        积分与周期回执必须同事务。若外层提交失败，账本发放、生命周期进度都回滚；
        重放按订阅/周期稳定键执行，既有回执不再调用端口。即使 worker 丢失应答，
        数据库事实足以恢复。异步消息不是成功凭据，也不用于直接扣钱。
        """
        at = utc(at)
        credits = self.guard()
        row = self.store.get(subscription_id, locked=True)
        counters = {"granted": 0, "skipped": 0, "expired": 0}
        if row["state"] in {"expired", "cancelled"} or (
            row["last_reconciled_at"] is not None and at < row["last_reconciled_at"]
        ):
            return {**self.view(row), **counters}
        plan = Plan(row["starts_at"], row["months"], row["monthly_points"])
        recorded = {cycle["period_index"] for cycle in self.store.cycles(subscription_id)}
        for index in range(plan.months):
            starts_at, ends_at = plan.period(index)
            if starts_at > at:
                break
            if index in recorded:
                continue
            batch_id = None
            state = "skipped"
            if at < ends_at:
                batch_id = credits.grant_cycle(
                    CycleGrant(subscription_id, index, plan.monthly_points, starts_at, ends_at)
                )
                # 回执须为实际批次 UUID；禁止把任意响应/支付状态当作本地发放成功。
                from uuid import UUID

                try:
                    require(
                        isinstance(batch_id, str) and str(UUID(batch_id)) == batch_id,
                        "INVALID_CYCLE_RECEIPT",
                        502,
                    )
                except (ValueError, TypeError, AttributeError):
                    require(False, "INVALID_CYCLE_RECEIPT", 502)
                state = "granted"
            self.store.add_cycle(
                subscription_id,
                {
                    "period_index": index,
                    "starts_at": starts_at,
                    "ends_at": ends_at,
                    "points": plan.monthly_points,
                    "state": state,
                    "batch_id": batch_id,
                    "processed_at": at,
                },
            )
            counters["granted" if state == "granted" else "skipped"] += 1
        if at >= plan.ends_at:
            state, next_due = "expired", None
            counters["expired"] = 1
        elif at < plan.starts_at:
            state, next_due = "scheduled", plan.starts_at
        else:
            state = "active"
            next_due = next(
                plan.period(i)[1] for i in range(plan.months) if plan.period(i)[0] <= at < plan.period(i)[1]
            )
        version = row["version"] + int(state != row["state"] or next_due != row["next_due_at"])
        updated = self.store.update(
            subscription_id,
            {
                "state": state,
                "version": version,
                "next_due_at": next_due,
                "last_reconciled_at": at,
            },
        )
        return {**self.view(updated), **counters}

    def cancel(
        self,
        subscription_id: str,
        version: int,
        key: str,
        *,
        at: datetime,
        executor: str,
        reason: str,
    ) -> Row:
        """立即停止会员有效性及未来发放，保留本周期已发额度直到原批次自然到期。

        不退款、不回收已消费/held、不缩减容量、不改订单。重复同键精确重放；
        另一取消请求或过期版本不能覆盖，计划不可取消后恢复。
        """
        request_key(key)
        audit_text(executor, 100)
        audit_text(reason, 500)
        require(type(version) is int and version > 0, "INVALID_VERSION", 422)
        at = utc(at)
        self.guard()
        row = self.store.get(subscription_id, locked=True)
        fingerprint = digest({"version": version, "executor": executor, "reason": reason})
        if row["cancellation_key"] == key:
            require(row["cancellation_fingerprint"] == fingerprint, "IDEMPOTENCY_CONFLICT")
            return dict(row["cancellation_result"])
        require(row["state"] != "cancelled", "SUBSCRIPTION_CANCELLED")
        require(row["state"] != "expired" and at < row["ends_at"], "SUBSCRIPTION_EXPIRED")
        require(row["version"] == version, "VERSION_CONFLICT")
        result = self.view({**row, "state": "cancelled", "version": version + 1, "next_due_at": None})
        self.store.update(
            subscription_id,
            {
                "state": "cancelled",
                "version": version + 1,
                "next_due_at": None,
                "cancelled_at": at,
                "cancellation_key": key,
                "cancellation_fingerprint": fingerprint,
                "cancellation_result": result,
                "cancellation_executor": executor,
                "cancellation_reason": reason,
            },
        )
        return result

    def process_due(self, *, at: datetime, limit: int = 100) -> Row:
        """一次只处理已认证主体的有界计划；账户锁先取一次，多订阅不会反向等待。"""
        at = utc(at)
        require(type(limit) is int and 1 <= limit <= 100, "INVALID_LIMIT", 422)
        self.guard()
        identifiers = self.store.due(at, limit)
        results = [self.reconcile(identifier, at=at) for identifier in identifiers]
        return {
            "processed": len(results),
            "granted": sum(row["granted"] for row in results),
            "skipped": sum(row["skipped"] for row in results),
            "expired": sum(row["expired"] for row in results),
        }

    def entitlements(self, *, at: datetime, limit: int = 100, after: str | None = None) -> list[Row]:
        """读取时按时间判断，worker 没运行也不能继续享有过期会员；不写账、不取锁。"""
        require(self.sandbox, "SANDBOX_DISABLED", 403)
        require(type(limit) is int and 1 <= limit <= 100, "INVALID_LIMIT", 422)
        return [self.view(row) for row in self.store.entitlements(utc(at), limit, after)]
