"""平台运营核对阶段费用：仅最小计量事实及依据编号，不读原文或调用供应商。

跨主体上下文从持久阶段行派生且finally恢复。目标所有者锁→真实账户→技术池；
版本、幂等、账本、执行态及只追加回执一次提交。核实超额须明确平台承担，
保留全部实际技术用量，客户最多扣原冻结帮豆预留。
"""

from contextlib import contextmanager
from collections.abc import Iterator
from datetime import UTC
from typing import Any
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.model_admin.config import operator_ids
from app.modules.model_admin.public import platform_scope
from app.modules.task_execution.domain import digest, require
from app.modules.task_execution.public import TaskExecution
from app.modules.workspace.public import TaskExecutionAccess
from .application import Accounting
from .infrastructure import charge_view
from .models import TaskCharge, TaskResolution
from .policy import points_for
from .schemas import ResolutionInput


@contextmanager
def owner_scope(session: Session, actor: Principal) -> Iterator[None]:
    pg = session.get_bind().dialect.name == "postgresql"
    keys = ("qxb.tenant", "qxb.user", "qxb.role")
    before = (
        {key: session.scalar(text("SELECT current_setting(:key,true)"), {"key": key}) for key in keys}
        if pg
        else {}
    )
    if pg:
        for key, value in zip(keys, (actor.tenant_id, actor.user_id, actor.role), strict=True):
            session.execute(text("SELECT set_config(:key,:value,true)"), {"key": key, "value": value})
    try:
        yield
    finally:
        if pg and session.is_active:
            for key in keys:
                session.execute(
                    text("SELECT set_config(:key,:value,true)"), {"key": key, "value": before[key] or ""}
                )


def receipt_view(row: TaskResolution) -> dict[str, Any]:
    created = row.created_at.replace(tzinfo=UTC) if row.created_at.tzinfo is None else row.created_at
    return {
        "id": row.id,
        "operator_id": row.operator_id,
        "created_at": created.astimezone(UTC).isoformat(),
        **row.receipt,
    }


class Review:
    def __init__(self, session: Session, actor: Principal):
        require(actor.user_id in operator_ids(), "PLATFORM_ADMIN_REQUIRED", 403)
        self.s, self.actor = session, actor

    def row(self, identifier: str) -> TaskCharge:
        with platform_scope(self.s):
            row = self.s.get(TaskCharge, identifier, populate_existing=True)
        require(row is not None, "TASK_USAGE_NOT_FOUND", 404)
        assert row is not None
        return row

    def pending(self, offset: int, limit: int) -> dict[str, Any]:
        with platform_scope(self.s):
            rows = self.s.scalars(
                select(TaskCharge)
                .where(TaskCharge.state == "review")
                .order_by(TaskCharge.created_at, TaskCharge.id)
                .offset(offset)
                .limit(limit)
            )
            return {
                "items": [
                    {**charge_view(row), "tenant_id": row.tenant_id, "owner_id": row.owner_id} for row in rows
                ],
                "offset": offset,
                "limit": limit,
            }

    def details(self, identifier: str) -> dict[str, Any]:
        row = self.row(identifier)
        return {**charge_view(row), "tenant_id": row.tenant_id, "owner_id": row.owner_id}

    def history(self, offset: int, limit: int) -> dict[str, Any]:
        with platform_scope(self.s):
            rows = self.s.scalars(
                select(TaskResolution)
                .order_by(TaskResolution.created_at.desc(), TaskResolution.id)
                .offset(offset)
                .limit(limit)
            )
            return {"items": [receipt_view(row) for row in rows], "offset": offset, "limit": limit}

    def resolve(self, identifier: str, key: str, values: ResolutionInput) -> dict[str, Any]:
        target = self.row(identifier)
        owner = Principal(target.owner_id, target.tenant_id, "member")
        fingerprint = digest({"charge_id": identifier, **values.model_dump()})
        with owner_scope(self.s, owner):
            access = TaskExecutionAccess(self.s, owner)
            access.lock()
            with platform_scope(self.s):
                old = self.s.scalar(
                    select(TaskResolution).where(
                        (TaskResolution.charge_id == identifier)
                        | (
                            (TaskResolution.operator_id == self.actor.user_id)
                            & (TaskResolution.request_key == key)
                        )
                    )
                )
            if old is not None:
                require(
                    old.charge_id == identifier
                    and old.operator_id == self.actor.user_id
                    and old.request_key == key
                    and old.fingerprint == fingerprint,
                    "TASK_USAGE_IDEMPOTENCY_CONFLICT",
                )
                return receipt_view(old)
            accounting = Accounting(self.s, owner)
            accounting.budget.lock()
            accounting.lock_pools(target.task_id)
            row = self.row(identifier)
            require(row.version == values.version and row.state == "review", "TASK_USAGE_REVIEW_CONFLICT")
            usage = values.usage(row.unit)
            units = accounting.observed(row, usage)
            require(units is not None, "TASK_USAGE_REVIEW_INVALID", 422)
            assert units is not None
            actual = points_for(units, int(row.snapshot["units_per_point"]))
            require(values.action != "release" or units == 0, "TASK_USAGE_REVIEW_INVALID", 422)
            require(values.action != "settle" or actual <= row.reserved_points, "TASK_USAGE_EXCEEDS_HOLD")
            require(
                values.action != "settle_capped" or actual > row.reserved_points, "TASK_USAGE_NO_EXCESS", 422
            )
            charged = min(actual, row.reserved_points)
            before = row.version
            accounting.settle(row, units, charged)
            charges = accounting.store.charges(row.task_id)
            state = (
                "review"
                if any(r.state == "review" for r in charges)
                else "settled"
                if any(r.settled_points for r in charges)
                else "released"
            )
            if row.stage == "memory_extraction":
                # 宿主命名空间由冻结快照绑定；不能拿报告ID或他人租约结案记忆。
                from app.modules.memory_candidates.public import close_model_usage

                require(
                    row.snapshot.get("kind") == "memory_extraction"
                    and row.snapshot.get("stage") == row.stage
                    and row.snapshot.get("task_id") == row.task_id,
                    "TASK_USAGE_REVIEW_CONFLICT",
                )
                close_model_usage(
                    self.s, owner, row.task_id, state, row.lease_token, row.snapshot["source_fingerprint"]
                )
            elif row.stage in {"memory_embedding", "memory_rerank"}:
                from app.modules.semantic_memory.public import close_usage

                require(
                    row.snapshot.get("kind") == row.stage
                    and row.snapshot.get("stage") == row.stage
                    and row.snapshot.get("task_id") == row.task_id,
                    "TASK_USAGE_REVIEW_CONFLICT",
                )
                close_usage(
                    self.s, owner, row.task_id, state, row.lease_token, row.snapshot["source_fingerprint"]
                )
            else:
                TaskExecution(self.s, owner, access).close_usage(row.task_id, state)
            receipt = TaskResolution(
                charge_id=identifier,
                operator_id=self.actor.user_id,
                request_key=key,
                fingerprint=fingerprint,
                receipt={
                    "charge_id": identifier,
                    "task_id": row.task_id,
                    "stage": row.stage,
                    "tenant_id": owner.tenant_id,
                    "owner_id": owner.user_id,
                    "version_before": before,
                    "version_after": row.version,
                    "unit": row.unit,
                    "quota_day": row.quota_day,
                    "input_tokens": row.input_tokens,
                    "output_tokens": row.output_tokens,
                    "audio_ms": row.audio_ms,
                    "request_count": row.request_count,
                    "actual_points": actual,
                    "charged_points": charged,
                    "waived_points": actual - charged,
                    "released_points": row.reserved_points - charged,
                    "state": row.state,
                    "pricing_version": row.snapshot["pricing_version"],
                    "action": values.action,
                    "evidence_ref": values.evidence_ref,
                    "reason": values.reason,
                },
            )
            with platform_scope(self.s):
                self.s.add(receipt)
                self.s.flush()
            return receipt_view(receipt)
