"""企业指标存储与授权。共享企业口径，隔离个人草稿。事务只由请求依赖提交。"""

from typing import Any
from sqlalchemy import case, func, select, text, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core import Principal
from app.identity import User
from app.modules.matters.public import owned_states
from .models import Metric, Origin


class MetricError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor
        self.tenant, self.uid = actor.tenant_id, actor.user_id

    def authorize(self, write: bool = False) -> None:
        """企业管理员与平台运营角色无关。写事务共享锁定当前身份，降权后旧令牌不再有效。"""
        stmt = select(User.id).where(
            User.id == self.uid, User.tenant_id == self.tenant, User.active.is_(True), User.role == "admin"
        )
        if self.actor.role != "admin" or not self.session.scalar(
            stmt.with_for_update(read=True) if write else stmt
        ):
            raise MetricError(403, "metric_access", "仅本企业在职管理员可管理经营指标")

    def lock(self, key: str) -> None:
        """同名建档、同一期修订与转卡分别互斥，等待后重读版本；只持有到事务结束。"""
        if self.session.get_bind().dialect.name == "postgresql":
            self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"metric:{self.tenant}:{key}"},
            )

    def _periods(self) -> Any:
        """列表、驾驶舱和主动提醒共用一个口径：先取每期最新版，再取每系列最近一期。"""
        ranked = (
            select(
                Metric.id,
                Metric.version,
                Metric.risk,
                Metric.series,
                Metric.period_end,
                Metric.period_start,
                func.row_number()
                .over(partition_by=Metric.id, order_by=Metric.version.desc())
                .label("revision"),
            )
            .where(Metric.tenant_id == self.tenant)
            .subquery()
        )
        current = (
            select(
                ranked,
                func.row_number()
                .over(
                    partition_by=ranked.c.series,
                    order_by=(ranked.c.period_end.desc(), ranked.c.period_start.desc()),
                )
                .label("period"),
            )
            .where(ranked.c.revision == 1)
            .cte()
        )
        return current

    def alerts(self) -> dict[str, str]:
        """一次查询仅投影预警行的编号、版本、级别；提醒不加载实绩或来源。"""
        current = self._periods().c
        rows = self.session.execute(
            select(current.id, current.version, current.risk).where(
                current.period == 1, current.risk.in_(("critical", "warning"))
            )
        )
        return {f"{identifier}:{version}": risk for identifier, version, risk in rows}

    def page(self, page: int, size: int, risk: str | None, *, latest_period: bool = False) -> dict[str, Any]:
        """同一快照筛选并计算总体计数；历史修正不得使旧风险重新出现在当前驾驶舱。"""
        current = self._periods()
        match = current.c.risk == risk if risk else true()
        # 驾驶舱展示的是健康总览中的当期红灯，不能用指标中心的历史风险
        # 列表截取前几条冒充。先确定每个序列的最新一期，再筛风险和分页。
        if latest_period:
            match = match & (current.c.period == 1)
        levels = ("critical", "warning", "pending", "healthy")
        stats = (
            select(
                func.count().filter(match).label("total"),
                *[
                    func.count().filter(current.c.period == 1, current.c.risk == level).label(level)
                    for level in levels
                ],
            )
            .select_from(current)
            .subquery()
        )
        priority = case({"critical": 0, "warning": 1, "pending": 2}, value=current.c.risk, else_=3)
        selected = (
            select(current.c.id, current.c.version, priority.label("priority"))
            .where(match)
            .order_by(priority, current.c.period_end.desc(), current.c.id)
            .limit(size)
            .offset((page - 1) * size)
            .subquery()
        )
        stmt = (
            select(Metric, stats)
            .select_from(stats)
            .outerjoin(selected, true())
            .outerjoin(
                Metric,
                (Metric.tenant_id == self.tenant)
                & (Metric.id == selected.c.id)
                & (Metric.version == selected.c.version),
            )
            .order_by(selected.c.priority, Metric.period_end.desc(), Metric.id)
        )
        rows = self.session.execute(stmt).all()
        counts = rows[0]._mapping
        health = {k: counts[k] for k in levels}
        health["overall"] = next((k for k in levels if health[k]), "pending")
        return {
            "items": [r[0] for r in rows if r[0] is not None],
            "total": counts["total"],
            "page": page,
            "page_size": size,
            "health": health,
        }

    def check_series(self, series: str, unit: str, direction: str) -> None:
        """相同名称不能跨期偷换单位或方向。更改口径请另建有区分度的名称。"""
        prior = self.session.execute(
            select(Metric.unit, Metric.direction)
            .where(Metric.tenant_id == self.tenant, Metric.series == series, Metric.version == 1)
            .limit(1)
        ).first()
        if prior and (prior.unit, prior.direction) != (unit, direction):
            raise MetricError(409, "metric_definition", "同名指标的单位和方向需保持一致")

    def at_version(self, identifier: str, version: int) -> Metric:
        """历史版本只追加；在已授权的企业内精确读取来源指定的口径。"""
        row = self.session.scalar(
            select(Metric).where(
                Metric.tenant_id == self.tenant, Metric.id == identifier, Metric.version == version
            )
        )
        if row is None:
            raise MetricError(404, "metric_version_missing", "指定指标版本不可用")
        return row

    def revisions(self, identifier: str, *, latest: bool = False) -> list[Metric]:
        stmt = (
            select(Metric)
            .where(Metric.tenant_id == self.tenant, Metric.id == identifier)
            .order_by(Metric.version.desc())
        )
        rows = list(self.session.scalars(stmt.limit(1) if latest else stmt))
        if not rows:
            raise MetricError(404, "metric_missing", "指标不存在或不可访问")
        return rows

    def links(self, identifier: str) -> list[dict[str, Any]]:
        """授权随原卡变化。只显示本人当前仍可见的事项，不缓存批准状态或行动数据。"""
        rows = list(
            self.session.scalars(
                select(Origin)
                .where(Origin.tenant_id == self.tenant, Origin.owner_id == self.uid, Origin.id == identifier)
                .order_by(Origin.version.desc())
            )
        )
        states = owned_states(self.session, self.actor, [x.matter_id for x in rows])
        return [
            {
                "version": x.version,
                "matter_id": x.matter_id,
                "matter_version": states[x.matter_id][0],
                "status": states[x.matter_id][1],
            }
            for x in rows
            if x.matter_id in states
        ]

    def replay(self, intent: str, digest: str) -> Metric | Origin | None:
        """同企业同操作人请求键串行化，跨入口重用不能改变已确认的操作。"""
        self.lock("key:" + intent)
        prior: Metric | Origin | None = self.session.scalar(
            select(Metric).where(Metric.tenant_id == self.tenant, Metric.intent == intent)
        )
        if prior is None:
            prior = self.session.scalar(
                select(Origin).where(
                    Origin.tenant_id == self.tenant, Origin.owner_id == self.uid, Origin.intent == intent
                )
            )
        if prior and prior.digest != digest:
            raise MetricError(409, "metric_key_conflict", "请求编号已用于其他操作，请刷新")
        return prior

    def append(self, row: Metric | Origin) -> None:
        """唯一约束兜底；任何冲突均由外层回滚，包括已经刷新但未提交的决策草稿。"""
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23505" or str(exc.orig).startswith(
                "UNIQUE constraint failed:"
            ):
                raise MetricError(409, "metric_duplicate", "该期指标或关联已存在，请刷新核对") from exc
            raise
