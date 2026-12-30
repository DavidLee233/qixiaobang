"""自有生命周期表的 SQLAlchemy 仓储；不导入 commerce 私有模型或写它的表。

所有读写限定 tenant/owner。账户锁由应用先经 commerce 公开端口获取，订阅行
锁只负责本模块串行化；唯一约束再次防止重复周期。这里只 flush，不提交。
PostgreSQL RLS/运行权限必须在主整合迁移配置；SQLite 只用于合成功能验证。
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from .domain import require
from .models import SubscriptionContract as Contract, SubscriptionCycle as Cycle
from .ports import Row


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session = session
        self.transaction: object = session
        self.scope = (actor.tenant_id, actor.user_id)

    def scope_filter(self, model: Any) -> tuple[Any, ...]:
        return model.tenant_id == self.scope[0], model.owner_id == self.scope[1]

    @staticmethod
    def row(model: Any) -> Row:
        result = {}
        for column in model.__table__.columns:
            value = getattr(model, column.name)
            # 仅 SQLite 测试回读会丢时区；线上 PG timestamptz 保持时区。
            if isinstance(value, datetime) and value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            result[column.name] = value
        return result

    def enroll(self, key: str, fingerprint: str, values: Row, result: Row) -> Row:
        dialect = self.session.get_bind().dialect.name
        insert: Any
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            insert = pg_insert
        else:
            require(dialect == "sqlite", "UNSUPPORTED_DATABASE", 503)
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            insert = sqlite_insert
        self.session.execute(
            insert(Contract)
            .values(
                **values,
                tenant_id=self.scope[0],
                owner_id=self.scope[1],
                enrollment_key=key,
                enrollment_fingerprint=fingerprint,
                enrollment_result=result,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "owner_id", "enrollment_key"])
        )
        contract = self.session.scalars(
            select(Contract)
            .where(
                *self.scope_filter(Contract),
                Contract.enrollment_key == key,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()
        require(contract.enrollment_fingerprint == fingerprint, "IDEMPOTENCY_CONFLICT")
        return dict(contract.enrollment_result)

    def contract(self, subscription_id: str, locked: bool = False) -> Contract:
        query = select(Contract).where(*self.scope_filter(Contract), Contract.id == subscription_id)
        if locked:
            query = query.with_for_update()
        found = self.session.scalar(query.execution_options(populate_existing=True))
        require(found is not None, "SUBSCRIPTION_NOT_FOUND", 404)
        assert found is not None
        return found

    def get(self, subscription_id: str, *, locked: bool = False) -> Row:
        return self.row(self.contract(subscription_id, locked))

    def update(self, subscription_id: str, values: Row) -> Row:
        contract = self.contract(subscription_id, locked=True)
        allowed = {
            "state",
            "version",
            "next_due_at",
            "last_reconciled_at",
            "cancelled_at",
            "cancellation_key",
            "cancellation_fingerprint",
            "cancellation_result",
            "cancellation_executor",
            "cancellation_reason",
        }
        require(values.keys() <= allowed, "IMMUTABLE_SUBSCRIPTION_PLAN")
        for key, value in values.items():
            setattr(contract, key, value)
        self.session.flush()
        return self.row(contract)

    def cycles(self, subscription_id: str) -> list[Row]:
        return [
            self.row(cycle)
            for cycle in self.session.scalars(
                select(Cycle)
                .where(
                    *self.scope_filter(Cycle),
                    Cycle.subscription_id == subscription_id,
                )
                .order_by(Cycle.period_index)
            )
        ]

    def add_cycle(self, subscription_id: str, values: Row) -> Row:
        cycle = Cycle(
            **values, subscription_id=subscription_id, tenant_id=self.scope[0], owner_id=self.scope[1]
        )
        self.session.add(cycle)
        self.session.flush()
        return self.row(cycle)

    def due(self, at: datetime, limit: int) -> list[str]:
        return list(
            self.session.scalars(
                select(Contract.id)
                .where(
                    *self.scope_filter(Contract),
                    Contract.state.in_(["scheduled", "active"]),
                    Contract.next_due_at <= at,
                )
                .order_by(Contract.next_due_at, Contract.id)
                .limit(limit)
            )
        )

    def entitlements(self, at: datetime, limit: int, after: str | None) -> list[Row]:
        query = select(Contract).where(
            *self.scope_filter(Contract),
            Contract.state.in_(["scheduled", "active"]),
            Contract.starts_at <= at,
            Contract.ends_at > at,
        )
        if after is not None:
            query = query.where(Contract.id > after)
        return [self.row(row) for row in self.session.scalars(query.order_by(Contract.id).limit(limit))]
