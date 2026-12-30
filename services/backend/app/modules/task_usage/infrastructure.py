"""本模块仓储：固定双权属、原日技术池和阶段状态，不提交事务。

调用者先锁workspace本人，再锁commerce账户，最后本模块技术池/阶段行。
token和音频池只属于会议/报告，不冒充跨全部供应商统一人民币费用限额。
"""

from typing import Any
from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.postgresql.dml import Insert as PgInsert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.dialects.sqlite.dml import Insert as SqliteInsert
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.model_admin.public import platform_scope
from .models import TaskCharge, TaskQuota


class Store:
    def __init__(self, session: Session, actor: Principal):
        self.s, self.actor = session, actor

    def query(self) -> Select[tuple[TaskCharge]]:
        # 恢复或运营结案可能在本事务等本人锁期间先行提交。即使调用方先读过
        # 同一阶段，锁后也须以数据库可见的最新状态为准；不能从 ORM 身份映射
        # 复用旧 dispatched 再结算一次。保留双权属过滤和正常的写前自动刷新。
        return (
            select(TaskCharge)
            .where(TaskCharge.tenant_id == self.actor.tenant_id, TaskCharge.owner_id == self.actor.user_id)
            .execution_options(populate_existing=True)
        )

    def charges(self, task_id: str) -> list[TaskCharge]:
        return list(
            self.s.scalars(
                self.query()
                .where(TaskCharge.task_id == task_id)
                .order_by(TaskCharge.created_at, TaskCharge.id)
            )
        )

    def by_token(self, token: str) -> TaskCharge | None:
        return self.s.scalar(self.query().where(TaskCharge.lease_token == token))

    def open_days(self) -> set[str]:
        """本人未关闭费用的日期并集，供整批维护统一锁序；不读取正文或跨主体行。"""
        return set(
            self.s.scalars(
                self.query()
                .with_only_columns(TaskCharge.quota_day)
                .where(TaskCharge.state.in_({"held", "dispatched", "review"}))
                .distinct()
            )
        )

    def quota(self, day: str, unit: str) -> TaskQuota:
        with platform_scope(self.s):
            statement: PgInsert | SqliteInsert
            if self.s.get_bind().dialect.name == "postgresql":
                statement = pg_insert(TaskQuota)
            else:
                statement = sqlite_insert(TaskQuota)
            self.s.execute(
                statement.values(
                    day=day, unit=unit, reserved_units=0, used_units=0, review_count=0
                ).on_conflict_do_nothing()
            )
            return self.s.scalars(
                select(TaskQuota)
                .where(TaskQuota.day == day, TaskQuota.unit == unit)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).one()

    def flush(self) -> None:
        # quota的RLS UPDATE只允许平台上下文；任何其它写入仍带本人的固定作用域。
        with platform_scope(self.s):
            self.s.flush()


def charge_view(row: TaskCharge) -> dict[str, Any]:
    """不返回路由/Key/来源/厂商正文；原始未知计量保留null。"""
    return {
        "id": row.id,
        "task_id": row.task_id,
        "stage": row.stage,
        # 0-based，对应创建时 sources 的稳定顺序；旧单源账本兼容缺省0。
        # minutes/其它非音频阶段没有来源顺序号，不能据此合并独立费用。
        "segment_index": row.snapshot.get("source_index", 0) if row.stage == "transcribe" else None,
        # 分章报告与音频来源编号分离，避免旧客户端按同一stage覆盖费用行。
        "report_section_index": row.snapshot.get("report_section_index") if row.stage == "report" else None,
        "version": row.version,
        "unit": row.unit,
        "state": row.state,
        "quota_day": row.quota_day,
        "reserved_units": row.reserved_units,
        "reserved_points": row.reserved_points,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "audio_ms": row.audio_ms,
        "request_count": row.request_count,
        "settled_points": row.settled_points,
        "pricing_version": row.snapshot["pricing_version"],
        "units_per_point": row.snapshot["units_per_point"],
    }
