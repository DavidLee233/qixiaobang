"""SQLAlchemy 持久适配；只操作本模块表，不提交事务或发起外部请求。

调用方先取得 workspace 所有者锁。版本 CAS 和数据库业务唯一键共同防止旧
worker/并发请求覆盖；任何失效/回写失败都由外层事务回滚，不吞数据库异常。
"""

from contextlib import AbstractContextManager
from dataclasses import fields
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core import Principal
from .domain import ExecutionError, Run, SourceRef, now, require
from .models import ExecutionRun, IntelligenceBaseline, IntelligenceEvent


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def scoped(self) -> Any:
        return select(ExecutionRun).where(
            ExecutionRun.tenant_id == self.actor.tenant_id,
            ExecutionRun.owner_id == self.actor.user_id,
        )

    @staticmethod
    def decode(row: ExecutionRun) -> Run:
        data = {f.name: getattr(row, f.name) for f in fields(Run)}
        data["sources"] = tuple(SourceRef(**ref) for ref in row.sources)
        if row.lease_until is not None and row.lease_until.tzinfo is None:
            data["lease_until"] = row.lease_until.replace(tzinfo=UTC)
        return Run(**data)

    @staticmethod
    def encode(run: Run) -> dict[str, Any]:
        data = {f.name: getattr(run, f.name) for f in fields(run)}
        data["sources"] = [ref.view() for ref in run.sources]
        return data

    def get(self, task_id: str) -> Run:
        # 同一事务中也可能通过批量 SQL 改写执行版本或成果。再次读取必须以
        # 当前双权属查询为准，不能因 Session 仍持有旧实体而错误放行旧会议。
        row = self.session.scalar(
            self.scoped().where(ExecutionRun.id == task_id).execution_options(populate_existing=True)
        )
        if row is None:
            raise ExecutionError("not_found", 404)
        return self.decode(row)

    def find(self, kind: str, request_key: str) -> Run | None:
        row = self.session.scalar(
            self.scoped().where(
                ExecutionRun.kind == kind,
                ExecutionRun.request_key == request_key,
            )
        )
        return None if row is None else self.decode(row)

    def insert(self, run: Run) -> None:
        self.session.add(
            ExecutionRun(**self.encode(run), tenant_id=self.actor.tenant_id, owner_id=self.actor.user_id)
        )
        self.session.flush()

    def savepoint(self) -> AbstractContextManager[object]:
        """保留外层已取得的本人锁。内层撤销时，账务、执行行及宿主投影一起回滚。

        只划定保存点，不能提交外层事务；数据库异常仍由调用方处理。
        """
        return self.session.begin_nested()

    def save(self, run: Run, expected_version: int) -> None:
        data = self.encode(run)
        # 意图身份及来源只在 INSERT 时固定。即使值未变也不写这些列，既防止
        # 运行中改换来源，也与迁移授予运行账号的最小列级 UPDATE 权限一致。
        for immutable in ("id", "kind", "title", "request_key", "sources", "dedupe_scope"):
            data.pop(immutable)
        result = self.session.execute(
            update(ExecutionRun)
            .where(
                ExecutionRun.id == run.id,
                ExecutionRun.tenant_id == self.actor.tenant_id,
                ExecutionRun.owner_id == self.actor.user_id,
                ExecutionRun.version == expected_version,
            )
            .values(**data, updated_at=now())
            .execution_options(synchronize_session=False)
        )
        require(cast(CursorResult[Any], result).rowcount == 1, "version_conflict")
        # CAS 使用显式 UPDATE，清除 identity map，避免同事务后续读取旧 ORM 版本。
        self.session.expire_all()

    def remember_event(self, scope: str, event_key: str, task_id: str) -> bool:
        """同一所有者锁内判重；唯一约束防御误接线，冲突不做成功兜底。"""
        key = (self.actor.tenant_id, self.actor.user_id, scope, event_key)
        if self.session.get(IntelligenceEvent, key) is not None:
            return False
        self.session.add(
            IntelligenceEvent(
                tenant_id=key[0], owner_id=key[1], scope=scope, event_key=event_key, task_id=task_id
            )
        )
        self.session.flush()
        return True

    def baseline_query(self) -> Any:
        """始终显式限定本人，SQLite测试同样不能依赖PG的RLS兜底。"""
        return select(IntelligenceBaseline).where(
            IntelligenceBaseline.tenant_id == self.actor.tenant_id,
            IntelligenceBaseline.owner_id == self.actor.user_id,
        )

    def baseline(self, scope: str, key: str) -> dict[str, Any] | None:
        row = self.session.scalar(
            self.baseline_query().where(
                IntelligenceBaseline.scope == scope, IntelligenceBaseline.fact_key == key
            )
        )
        return None if row is None else {"task_id": row.task_id, "data": dict(row.data)}

    def save_baseline(self, scope: str, key: str, task_id: str, data: dict[str, Any]) -> bool:
        """本人锁+复合主键串行写入；每主体最多1024口径，满时不驱逐其它有效基线。

        不自行提交。存储错误向外传播并回滚成果/费用/事件/提醒；不能把写失败
        当作没有变化，或重新调用模型修补。上层已经验证任务及来源有效。
        """
        row = self.session.scalar(
            self.baseline_query().where(
                IntelligenceBaseline.scope == scope, IntelligenceBaseline.fact_key == key
            )
        )
        if row is None:
            count = self.session.scalar(self.baseline_query().with_only_columns(func.count())) or 0
            if count >= 1024:
                return False
            self.session.add(
                IntelligenceBaseline(
                    tenant_id=self.actor.tenant_id,
                    owner_id=self.actor.user_id,
                    scope=scope,
                    fact_key=key,
                    task_id=task_id,
                    data=data,
                )
            )
        else:
            row.task_id, row.data = task_id, data
        self.session.flush()
        return True

    def forget_baseline(self, scope: str, key: str) -> None:
        """仅清理已确定失效的本人口径；短暂数据库失败不能当撤权。"""
        self.session.execute(
            delete(IntelligenceBaseline).where(
                IntelligenceBaseline.tenant_id == self.actor.tenant_id,
                IntelligenceBaseline.owner_id == self.actor.user_id,
                IntelligenceBaseline.scope == scope,
                IntelligenceBaseline.fact_key == key,
            )
        )

    def drop_baselines(self, task_id: str | None = None) -> None:
        """删源/撤权/注销同事务抹除派生引文；不删除旧任务及账务审计事实。"""
        statement = delete(IntelligenceBaseline).where(
            IntelligenceBaseline.tenant_id == self.actor.tenant_id,
            IntelligenceBaseline.owner_id == self.actor.user_id,
        )
        if task_id is not None:
            statement = statement.where(IntelligenceBaseline.task_id == task_id)
        self.session.execute(statement)

    def pending(self, at: datetime, limit: int) -> list[str]:
        """只返回本人候选 ID，不在扫描时抢锁；实际领取在本人锁下重新判定。

        缺失截止时间或令牌的运行行没有有效租约，不能被 SQL 的 NULL 比较永久漏掉。
        补扫优先收口失效租约，防止长任务不断排队占满第一页而拖延未知费用核对。
        """
        return list(
            self.session.scalars(
                select(ExecutionRun.id)
                .where(
                    ExecutionRun.tenant_id == self.actor.tenant_id,
                    ExecutionRun.owner_id == self.actor.user_id,
                    or_(
                        ExecutionRun.status == "queued",
                        and_(
                            ExecutionRun.status == "running",
                            or_(
                                ExecutionRun.lease_until <= at,
                                ExecutionRun.lease_until.is_(None),
                                ExecutionRun.lease_token.is_(None),
                                ExecutionRun.lease_token == "",
                            ),
                        ),
                    ),
                )
                .order_by((ExecutionRun.status == "running").desc(), ExecutionRun.created_at, ExecutionRun.id)
                .limit(limit)
            )
        )

    def retained(self, offset: int, limit: int) -> list[str]:
        """清理只分页读取本人的含成果/在途意图 ID，不拉入全体用户的正文。"""
        return list(
            self.session.scalars(
                self.scoped()
                .with_only_columns(ExecutionRun.id)
                .order_by(ExecutionRun.id)
                .offset(offset)
                .limit(limit)
            )
        )

    def redact(self) -> int:
        """注销专用清理不回写宿主：宿主可能已被先前清理清空，仍须可重复抹除。

        已外发记录保留 unknown/review，不释放不确定费用或重新排队；不删除幂等键。
        """
        self.drop_baselines()
        result = self.session.execute(
            update(ExecutionRun)
            .where(
                ExecutionRun.tenant_id == self.actor.tenant_id,
                ExecutionRun.owner_id == self.actor.user_id,
            )
            .values(
                title="",
                result=None,
                checkpoint=None,
                lease_token=None,
                lease_until=None,
                retry_allowed=False,
                error_code="account_deleted",
                version=ExecutionRun.version + 1,
                status=case((ExecutionRun.dispatched.is_(True), "unknown"), else_="cancelled"),
                usage_state=case(
                    (ExecutionRun.dispatched.is_(True), "review"), else_=ExecutionRun.usage_state
                ),
                updated_at=now(),
            )
            .execution_options(synchronize_session=False)
        )
        self.session.expire_all()
        return cast(CursorResult[Any], result).rowcount
