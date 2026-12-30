"""候选仓储：SQL 双作用域过滤；无 commit、无网络。先由工作区门面取本人锁。

本地队列与受管模型意图分开筛选：本地计算可重跑，模型表持久化唯一租约、
发送与费用状态，许可后失败绝不回到可重投队列。仓储只执行作用域内的有界
读写；本人锁、事务边界、版本校验与费用结案由应用层协调，不隐式提交。
"""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session
from app.core import Principal
from .models import MemoryCandidate, MemoryModelRun
from .domain import CandidateError


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def rows(
        self, *, limit: int | None = None, offset: int = 0, local_only: bool = False, **filters: Any
    ) -> list[dict[str, Any]]:
        stmt = select(MemoryCandidate).where(
            MemoryCandidate.tenant_id == self.actor.tenant_id, MemoryCandidate.owner_id == self.actor.user_id
        )
        for key, value in filters.items():
            stmt = stmt.where(getattr(MemoryCandidate, key) == value)
        if local_only:
            # 模型意图一旦建立，永不落回可重复本地队列；模型执行器拥有其收尾。
            # 双权属关联与强制RLS并用，不通过其它企业的同ID行阻断本人处理。
            stmt = stmt.where(
                ~select(MemoryModelRun.id)
                .where(
                    MemoryModelRun.id == MemoryCandidate.id,
                    MemoryModelRun.tenant_id == MemoryCandidate.tenant_id,
                    MemoryModelRun.owner_id == MemoryCandidate.owner_id,
                )
                .exists()
            )
        # 分页及 worker 领取在 SQL 端限制结果，不把本人全部候选正文加载后再切片。
        # 清理用例仍可显式读取完整本人集合；所有路径继续保留双作用域过滤和 RLS。
        stmt = stmt.order_by(MemoryCandidate.created_at, MemoryCandidate.id).offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        return [
            self.view(row) for row in self.session.scalars(stmt.execution_options(populate_existing=True))
        ]

    def count(self) -> int:
        """总数只做聚合，既不读取事实正文，也不扩大为全租户或平台目录。"""
        return int(
            self.session.scalar(
                select(func.count())
                .select_from(MemoryCandidate)
                .where(
                    MemoryCandidate.tenant_id == self.actor.tenant_id,
                    MemoryCandidate.owner_id == self.actor.user_id,
                )
            )
            or 0
        )

    @staticmethod
    def view(row: MemoryCandidate) -> dict[str, Any]:
        return {column.name: deepcopy(getattr(row, column.name)) for column in row.__table__.columns}

    def get(self, resource_id: str) -> dict[str, Any]:
        rows = self.rows(id=resource_id)
        if not rows:
            raise CandidateError(404, "candidate_not_found", "候选不存在或不可访问")
        return rows[0]

    def add(self, **values: Any) -> dict[str, Any]:
        row = MemoryCandidate(tenant_id=self.actor.tenant_id, owner_id=self.actor.user_id, **values)
        self.session.add(row)
        self.session.flush()
        return self.view(row)

    def change(self, resource_id: str, **values: Any) -> dict[str, Any]:
        current = self.get(resource_id)
        row = self.session.get(MemoryCandidate, current["id"])
        assert row is not None
        for key, value in values.items():
            setattr(row, key, value)
        row.version += 1
        row.updated_at = datetime.now(UTC)
        self.session.flush()
        return self.view(row)


class ModelStore:
    """模型执行仓储；调用者先锁本人scope，所有定位继续限定企业及本人。

    不实现自动重试或跨主体正文扫描。强制RLS为数据库兜底，SQL显式权属条件
    保证SQLite合成环境和运维误设上下文时仍不能把任意task_id当作授权。
    """

    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def query(self) -> Select[tuple[MemoryModelRun]]:
        return select(MemoryModelRun).where(
            MemoryModelRun.tenant_id == self.actor.tenant_id,
            MemoryModelRun.owner_id == self.actor.user_id,
        )

    def get(self, identifier: str) -> MemoryModelRun:
        row = self.session.scalar(
            self.query().where(MemoryModelRun.id == identifier).execution_options(populate_existing=True)
        )
        if row is None:
            raise CandidateError(404, "model_extraction_not_found", "记忆提取任务不存在或不可访问")
        return row

    def pending(self, limit: int = 20) -> list[str]:
        return list(
            self.session.scalars(
                self.query()
                .with_only_columns(MemoryModelRun.id)
                .where(MemoryModelRun.status.in_(("queued", "running")))
                .order_by(MemoryModelRun.created_at, MemoryModelRun.id)
                .limit(limit)
            )
        )

    def add(self, **values: Any) -> None:
        self.session.add(
            MemoryModelRun(tenant_id=self.actor.tenant_id, owner_id=self.actor.user_id, **values)
        )
        self.session.flush()

    def save(self, row: MemoryModelRun) -> None:
        row.version += 1
        self.session.flush()
