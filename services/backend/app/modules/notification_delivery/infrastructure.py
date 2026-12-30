"""通知私有仓储：每条查询双权属，锁序统一先 workspace 本人 scope。

返回普通映射，不把 ORM 模型作为 HTTP/领域对象。这里不提交、不外发；
所有异常交调用者回滚，唯一约束兜底应用锁与幂等。每页最多100条。
"""

from typing import Any
from datetime import datetime
from collections.abc import Iterator
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core import Principal
from . import models as m
from .domain import require, instant


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def query(self, model: Any) -> Any:
        return select(model).where(
            model.tenant_id == self.actor.tenant_id, model.owner_id == self.actor.user_id
        )

    @staticmethod
    def view(row: Any) -> dict[str, Any]:
        values = {column.name: getattr(row, column.name) for column in row.__table__.columns}
        return {
            key: instant(value) if isinstance(value, datetime) else value for key, value in values.items()
        }

    def rows(self, kind: str, *, limit: int = 100, **filters: Any) -> list[dict[str, Any]]:
        model = getattr(m, kind)
        query = self.query(model)
        for key, value in filters.items():
            query = query.where(getattr(model, key) == value)
        return [
            self.view(row)
            for row in self.session.scalars(
                query.order_by(model.created_at, model.id)
                .limit(limit)
                .execution_options(populate_existing=True)
            )
        ]

    def get(self, kind: str, identifier: str) -> dict[str, Any]:
        rows = self.rows(kind, id=identifier)
        require(rows, "not_found", 404)
        return rows[0]

    def add(self, kind: str, **values: Any) -> dict[str, Any]:
        row = getattr(m, kind)(tenant_id=self.actor.tenant_id, owner_id=self.actor.user_id, **values)
        self.session.add(row)
        self.session.flush()
        return self.view(row)

    def change(self, kind: str, identifier: str, **values: Any) -> dict[str, Any]:
        model = getattr(m, kind)
        row = self.session.scalar(
            self.query(model)
            .where(model.id == identifier)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        require(row is not None, "not_found", 404)
        for key, value in values.items():
            setattr(row, key, value)
        self.session.flush()
        return self.view(row)

    def due(self, at: Any) -> list[str]:
        """租约过期也入恢复窗口；unknown/终态不会再次领用。"""
        from sqlalchemy import and_, or_

        row = m.Delivery
        return list(
            self.session.scalars(
                self.query(row)
                .with_only_columns(row.id)
                .where(
                    or_(
                        and_(row.state.in_(("queued", "retry_wait")), row.next_attempt_at <= at),
                        and_(row.state == "sending", row.lease_until <= at),
                    )
                )
                .order_by(row.created_at, row.id)
                .limit(20)
            )
        )

    def all_deliveries(self, device_id: str | None = None) -> Iterator[str]:
        """生命周期清理不受页面100条截断；只载入编号，再逐条清理最小事实。"""
        query = self.query(m.Delivery).with_only_columns(m.Delivery.id).where(m.Delivery.state != "cancelled")
        if device_id is not None:
            query = query.where(m.Delivery.device_id == device_id)
        for batch in self.session.scalars(query).partitions(256):
            yield from batch
