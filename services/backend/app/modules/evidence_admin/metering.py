"""第三方资料出站的持久计量；只处理平台数据，不处理用户授权或网络。

许可与业务步骤在同一事务内提交。次数和预估费用在许可时全额占用，无论
超时、失败、进程中断还是后来停用都不退款。若持久化失败，由外层回滚，
禁止发请求。这里不写帮豆、订单、支付或模型用量。
"""

from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import Select, func, select, text, update
from sqlalchemy.orm import Session

from app.modules.model_admin.public import platform_scope
from .models import EvidenceCall as Call
from .schemas import KINDS, Kind, Limits, Usage

Origin = Literal["decision", "intelligence", "ocr"]
# 单次传输最长 8 秒；提交/轮询可能各含两次传输。给验权及解析留足余量。
# 期限只回收执行槽，绝不删除防重键、退还费用或重试旧请求。
LEASE_SECONDS = 120


class CallDenied(Exception):
    """只携带安全原因；上层明确终止任务，不降级成另一次调用。"""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def lock_kind(session: Session, kind: Kind) -> None:
    """与发布、停用共用固定命名空间，首发前没有配置行也能互斥。

    在默认 READ COMMITTED 下，拿锁后再读发布版、最近许可和在途数。
    不用进程内锁，事务结束自动释放。SQLite 仅用于单进程合成测试；
    同一日序号或同一步骤发生写冲突时数据库拒绝提交，不允许出站。
    """
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(1364746819, :slot)"),
            {"slot": KINDS.index(kind)},
        )


def instant(session: Session) -> datetime:
    """多 worker 同用数据库时钟，特别是等待锁跨过 UTC 零点时不能用事务开始时间。"""
    if session.get_bind().dialect.name == "postgresql":
        current: datetime = session.execute(text("SELECT clock_timestamp()")).scalar_one()
        return current.astimezone(UTC)
    return datetime.now(UTC)


def _active(kind: Kind, at: datetime) -> Select[tuple[int]]:
    return (
        select(func.count())
        .select_from(Call)
        .where(Call.kind == kind, Call.outcome == "active", Call.lease_until > at)
    )


def usage(session: Session, kind: Kind) -> Usage:
    """调用方已验平台权限。单次查询返回今日合计及跨日有效租约。

    崩溃无需定时任务修账：超期未回写在查询时直接归为不确定；成本按
    每条许可的单价快照相加，未定价单列，不能用当前单价追溯重算。
    """
    at = instant(session)
    day = at.date().isoformat()
    expired = (Call.outcome == "active") & (Call.lease_until <= at)
    row = session.execute(
        select(
            _active(kind, at).scalar_subquery().label("busy"),
            func.count().label("calls"),
            func.coalesce(func.sum(Call.unit_cost_fen), 0).label("cost"),
            func.count().filter(Call.unit_cost_fen.is_(None)).label("unpriced"),
            func.count().filter((Call.outcome == "uncertain") | expired).label("uncertain"),
        )
        .select_from(Call)
        .where(Call.kind == kind, Call.utc_day == day)
    ).one()
    return Usage(
        utc_day=day,
        active=row.busy,
        calls=row.calls,
        estimated_fen=row.cost,
        unpriced=row.unpriced,
        uncertain=row.uncertain,
    )


def reserve(
    session: Session,
    origin: Origin,
    run_id: str,
    kind: Kind,
    step: int,
    version: int,
    limits: Limits,
    scope_digest: str | None = None,
    scope_limit: int | None = None,
) -> None:
    """仅在持有能力锁并重验发布代次后调用。失败必须回滚宿主许可。

    价格与日序号一起冻结，换版只影响下一次。精确到分，刚好等于上限可发；
    若新预算低于已有占用则停止新增。旧配置没有单价时只执行并发和次数。
    """
    with platform_scope(session):
        at = instant(session)
        day = at.date().isoformat()
        if session.get(Call, (origin, run_id, kind, step)) is not None:
            raise CallDenied("external_sources_duplicate")
        if kind == "ocr":
            # 在相同能力锁与 UTC 日内检查企业页数，跨任务、恢复、重新发布累计。
            if (
                not scope_digest
                or not scope_limit
                or session.execute(
                    select(func.count())
                    .select_from(Call)
                    .where(Call.kind == kind, Call.utc_day == day, Call.scope_digest == scope_digest)
                ).scalar_one()
                >= scope_limit
            ):
                raise CallDenied("external_sources_budget_exhausted")
        if session.execute(_active(kind, at)).scalar_one() >= limits.max_concurrent:
            raise CallDenied("external_sources_busy")
        last = session.execute(
            select(Call.ordinal, Call.cumulative_fen)
            .where(Call.kind == kind, Call.utc_day == day)
            .order_by(Call.ordinal.desc())
            .limit(1)
        ).one_or_none()
        count, cost = (0, 0) if last is None else (last.ordinal, last.cumulative_fen)
        next_cost = cost + (limits.unit_cost_fen or 0)
        if count >= limits.daily_calls or (
            limits.daily_budget_fen is not None and next_cost > limits.daily_budget_fen
        ):
            raise CallDenied("external_sources_budget_exhausted")
        session.add(
            Call(
                origin=origin,
                scope_digest=scope_digest,
                run_id=run_id,
                kind=kind,
                step=step,
                utc_day=day,
                ordinal=count + 1,
                published_version=version,
                unit_cost_fen=limits.unit_cost_fen,
                cumulative_fen=next_cost,
                started_at=at,
                lease_until=at + timedelta(seconds=LEASE_SECONDS),
                outcome="active",
            )
        )
        session.flush()


def finish(session: Session, origin: Origin, run_id: str, kind: Kind, step: int, returned: bool) -> None:
    """独立短事务只收口自己的许可。超期或异常均不确认成功；迟到不能覆盖终态。"""
    with platform_scope(session):
        at = instant(session)
        result = session.scalar(
            update(Call)
            .where(
                Call.origin == origin,
                Call.run_id == run_id,
                Call.kind == kind,
                Call.step == step,
                Call.outcome == "active",
                Call.lease_until > at,
            )
            .values(outcome="returned" if returned else "uncertain", finished_at=at)
            .returning(Call.ordinal)
        )
        if result is None and returned:
            raise CallDenied("external_sources_interrupted")
