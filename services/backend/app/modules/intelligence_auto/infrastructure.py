"""自动情报SQL适配器：每条查询显式双权属过滤，另由数据库强制RLS兜底。

返回领域值对象，不把ORM交给应用层。调用者先取得workspace scope锁，再按
版本CAS写本模块；不commit，不获取其它主体锁，不吞并发/外键或连接异常。
"""

from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, cast
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from app.core import Principal
from .domain import Evidence, Scan, Schedule, aware, require
from .models import AutoEvidence, AutoScan, AutoSchedule


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def scoped(self, model: Any) -> Any:
        return (
            select(model)
            .where(model.tenant_id == self.actor.tenant_id, model.owner_id == self.actor.user_id)
            .execution_options(populate_existing=True)
        )

    def identity(self) -> dict[str, str]:
        return {"tenant_id": self.actor.tenant_id, "owner_id": self.actor.user_id}

    @staticmethod
    def decode_scan(row: AutoScan) -> Scan:
        values = {key: getattr(row, key) for key in Scan.__dataclass_fields__}
        values["queries"] = tuple(values["queries"])
        for key in ("since", "until", "created_at", "lease_until"):
            if values[key] is not None:
                values[key] = aware(values[key])
        return Scan(**values)

    def schedule(self) -> Schedule:
        row = self.session.scalar(self.scoped(AutoSchedule))
        if row is None:
            return Schedule()
        return Schedule(
            row.version,
            row.enabled,
            row.interval_hours,
            tuple(row.queries),
            row.authorization_stamp,
            None if row.next_run_at is None else aware(row.next_run_at),
            row.attention,
        )

    def save_schedule(self, value: Schedule, expected: int) -> None:
        values = asdict(value)
        values["queries"] = list(value.queries)
        if expected == 0:
            self.session.add(AutoSchedule(**self.identity(), **values))
        else:
            result = self.session.execute(
                update(AutoSchedule)
                .where(
                    AutoSchedule.tenant_id == self.actor.tenant_id,
                    AutoSchedule.owner_id == self.actor.user_id,
                    AutoSchedule.version == expected,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            require(cast(CursorResult[Any], result).rowcount == 1, "version_conflict")
        self.session.flush()
        self.session.expire_all()

    def scan(self, identifier: str) -> Scan:
        row = self.session.scalar(self.scoped(AutoScan).where(AutoScan.id == identifier))
        require(row is not None, "not_found", 404)
        assert row is not None
        return self.decode_scan(row)

    def add_scan(self, value: Scan) -> None:
        values = asdict(value)
        values["queries"] = list(value.queries)
        self.session.add(AutoScan(**self.identity(), **values))
        self.session.flush()

    def save_scan(self, value: Scan, expected: int) -> None:
        # 固定查询、窗口、授权、身份与slot仅INSERT时写，运行过程中不得换材料。
        keys = (
            "version",
            "status",
            "lease_token",
            "lease_until",
            "dispatched",
            "requests",
            "source_count",
            "task_id",
            "reason",
        )
        result = self.session.execute(
            update(AutoScan)
            .where(
                AutoScan.tenant_id == self.actor.tenant_id,
                AutoScan.owner_id == self.actor.user_id,
                AutoScan.id == value.id,
                AutoScan.version == expected,
            )
            .values(**{key: getattr(value, key) for key in keys})
            .execution_options(synchronize_session=False)
        )
        require(cast(CursorResult[Any], result).rowcount == 1, "version_conflict")
        self.session.expire_all()

    def pending(self, at: datetime) -> list[str]:
        return list(
            self.session.scalars(
                self.scoped(AutoScan)
                .with_only_columns(AutoScan.id)
                .where(
                    or_(
                        AutoScan.status == "queued",
                        and_(AutoScan.status == "running", AutoScan.lease_until <= at),
                    )
                )
                .order_by(AutoScan.created_at, AutoScan.id)
                .limit(20)
            )
        )

    def count_day(self, at: datetime) -> int:
        start = at.replace(hour=0, minute=0, second=0, microsecond=0)
        return int(
            self.session.scalar(
                self.scoped(AutoScan)
                .with_only_columns(func.count())
                .where(AutoScan.created_at >= start, AutoScan.created_at < start + timedelta(days=1))
            )
            or 0
        )

    def runs(self, page: int, size: int) -> tuple[list[Scan], int]:
        require(
            type(page) is int and page > 0 and type(size) is int and 1 <= size <= 100, "invalid_page", 422
        )
        statement = self.scoped(AutoScan)
        total = int(self.session.scalar(statement.with_only_columns(func.count())) or 0)
        rows = self.session.scalars(
            statement.order_by(AutoScan.created_at.desc(), AutoScan.id).offset((page - 1) * size).limit(size)
        )
        return [self.decode_scan(row) for row in rows], total

    def add_evidence(self, value: Evidence) -> None:
        self.session.add(AutoEvidence(**self.identity(), **asdict(value)))
        self.session.flush()

    def evidence(self, identifier: str) -> Evidence:
        row = self.session.scalar(self.scoped(AutoEvidence).where(AutoEvidence.id == identifier))
        require(row is not None, "not_found", 404)
        assert row is not None
        return Evidence(
            row.id,
            row.scan_id,
            row.title,
            row.content,
            row.url,
            aware(row.published_at),
            aware(row.fetched_at),
            row.fingerprint,
        )

    def redact(self) -> int:
        """账号清理同事务关闭周期、抹查询和网页正文，保留许可/去重最小事实。"""
        self.session.execute(
            update(AutoSchedule)
            .where(
                AutoSchedule.tenant_id == self.actor.tenant_id, AutoSchedule.owner_id == self.actor.user_id
            )
            .values(
                enabled=False,
                queries=[],
                authorization_stamp="",
                next_run_at=None,
                attention="account_deleted",
                version=AutoSchedule.version + 1,
            )
        )
        self.session.execute(
            update(AutoScan)
            .where(AutoScan.tenant_id == self.actor.tenant_id, AutoScan.owner_id == self.actor.user_id)
            .values(
                queries=[],
                status="cancelled",
                reason="account_deleted",
                lease_token=None,
                lease_until=None,
                version=AutoScan.version + 1,
            )
        )
        result = self.session.execute(
            update(AutoEvidence)
            .where(
                AutoEvidence.tenant_id == self.actor.tenant_id, AutoEvidence.owner_id == self.actor.user_id
            )
            .values(title="", content="", url="")
        )
        self.session.expire_all()
        return cast(CursorResult[Any], result).rowcount
