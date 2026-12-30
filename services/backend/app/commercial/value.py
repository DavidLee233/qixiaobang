"""经营价值的离线口径。输入是同一授权快照的最小事件投影，不读库、不调用服务。

调用方负责业务授权、稳定的跨表快照和完整历史；这里拒绝混入其他企业的数据。
所有索引只在本次调用内使用，重复运行不写状态；输出与错误不回显标识和业务正文。
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any

_BEIJING = timezone(timedelta(hours=8))
_OUTCOMES = {"approved", "rejected", "deferred", "needs_info"}


@dataclass(frozen=True)
class Decision:
    """事项版本投影；以 pending 版本定位一次提交，不能按事项号取最后一次决定。"""

    tenant_id: str
    matter_id: str
    version: int
    at: datetime
    status: str


@dataclass(frozen=True)
class ActionEvent:
    """行动历史与主记录按企业和行动号联接；截止日必须是事件当时值。"""

    tenant_id: str
    action_id: str
    version: int
    at: datetime
    operation: str
    status: str
    due_date: date
    matter_id: str
    matter_version: int


@dataclass(frozen=True)
class Review:
    """at 取复盘版本的 updated_at；met 取服务端判定，不传入任何指标值或经验。"""

    tenant_id: str
    action_id: str
    version: int
    at: datetime
    action_version: int
    status: str
    met: bool | None


def _day(at: datetime) -> date:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("事件时间必须带时区")
    return at.astimezone(_BEIJING).date()


def _rate(numerator: int, denominator: int) -> dict[str, int | float | None]:
    # 保留原始分子分母。没有样本与有样本但全部失败是两种不同结果。
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": round(numerator / denominator, 6) if denominator else None,
    }


def _history[T: (Decision, ActionEvent, Review)](
    rows: Iterable[T], tenant_id: str, end: date
) -> dict[str, dict[int, T]]:
    """先排除观察期后的事件，再按原始业务主键去重。允许逆序导出和跨页重叠。

    同键不同事实、时间倒序都无法从输入判断哪份可信，整批拒算，不按读取顺序选赢家。
    缺少某个版本则交各指标独立判定：例如缺复盘不能抹去已发生的行动验收。
    """
    result: dict[str, dict[int, T]] = defaultdict(dict)
    for row in rows:
        if row.tenant_id != tenant_id:
            raise ValueError("统计批次不能混入其他企业")
        if _day(row.at) >= end:
            continue
        key = row.matter_id if isinstance(row, Decision) else row.action_id
        if not key.strip() or type(row.version) is not int or row.version < 1:
            raise ValueError("缺少有效事件编号或版本")
        if result[key].setdefault(row.version, row) != row:
            raise ValueError("相同业务版本出现冲突")
    for versions in result.values():
        times = [versions[v].at for v in sorted(versions)]
        if any(a > b for a, b in zip(times, times[1:])):
            raise ValueError("版本时间倒序")
    return result


def _decisions(
    histories: dict[str, dict[int, Decision]], start: date
) -> tuple[dict[str, Any], dict[tuple[str, int], datetime]]:
    """按提交日入组，后继版本明确决定才计时。单独保留窗前批准，以便定位跨期派工。"""
    submitted = withdrawn = approved = unmatched = 0
    seconds: list[float] = []
    approvals: dict[tuple[str, int], datetime] = {}
    for mid, versions in histories.items():
        for version, row in versions.items():
            if row.status not in _OUTCOMES | {"pending", "draft"}:
                raise ValueError("事项状态无效")
            if row.status in _OUTCOMES:
                previous = versions.get(version - 1)
                if previous is None or previous.status != "pending":
                    unmatched += int(_day(row.at) >= start)
                elif row.status == "approved":
                    approvals[mid, version] = row.at
            if row.status != "pending" or _day(row.at) < start:
                continue
            submitted += 1
            following = versions.get(version + 1)
            if following is None:
                continue
            if following.status == "draft":
                withdrawn += 1
            elif following.status in _OUTCOMES:
                approved += int(following.status == "approved")
                seconds.append((following.at - row.at).total_seconds())
            else:
                raise ValueError("相邻版本不能重复提请审批")
    return {
        "decision_seconds": {
            "count": len(seconds),
            "mean": round(sum(seconds) / len(seconds), 6) if seconds else None,
            "median": median(seconds) if seconds else None,
        },
        "approval_rate": _rate(approved, submitted),
        "withdrawn": withdrawn,
        "unresolved": submitted - withdrawn - len(seconds),
        "unmatched_decisions": unmatched,
    }, approvals


def _review(latest: Review) -> Review | None:
    """只认同次验收的最新终态。放弃沉淀仍然完成了经营复盘，草稿则不算。"""
    if latest.status == "pending":
        return None
    if latest.status not in ("confirmed", "dismissed"):
        raise ValueError("复盘状态无效")
    if latest.met is not None and type(latest.met) is not bool:
        raise ValueError("达标判定必须是布尔值或缺失")
    return latest


@dataclass
class _Round:
    """一轮批准可派多项行动；只有全部收口且至少一项验收，才形成应复盘轮次。"""

    closed_at: date = date.min
    accepted: int = 0
    reviewed: int = 0
    incomplete: bool = False


def aggregate(
    *,
    tenant_id: str,
    start: date,
    end: date,
    decisions: Iterable[Decision],
    actions: Iterable[ActionEvent],
    reviews: Iterable[Review],
) -> dict[str, Any]:
    """统计北京自然日 [start, end)，只返回汇总。须提供窗前关联历史，不用当前主表状态回填。

    三个队列分别以提交、原到期、实际验收入组。行动在原事项修订后仍独立履约，
    所以批准历史不可用时保留可核实的行动事实，但禁止把它挂到另一轮批准。
    """
    if not tenant_id.strip() or type(start) is not date or type(end) is not date or start >= end:
        raise ValueError("请指定企业和有效观察窗口")
    metrics, approvals = _decisions(_history(decisions, tenant_id, end), start)
    events = _history(actions, tenant_id, end)
    observations = _history(reviews, tenant_id, end)
    rounds: dict[tuple[str, int], _Round] = defaultdict(_Round)
    due = punctual = extended = cancelled = late = open_due = 0
    accepted = covered = known = met = 0
    missing_create = missing_approval = unmatched_reviews = 0

    for action_id, versions in events.items():
        history = [versions[v] for v in sorted(versions)]
        first = history[0]
        key = first.matter_id, first.matter_version
        if any((r.matter_id, r.matter_version) != key for r in history):
            raise ValueError("同一行动不能跨批准轮次")
        group = rounds[key]
        if first.version != 1 or first.operation != "create" or type(first.due_date) is not date:
            # 无法恢复原截止日，不能用延期后的日期替代，也不能把不完整轮次算成全覆盖。
            missing_create += 1
            group.incomplete = True
            continue
        if type(first.matter_version) is not int or key not in approvals or first.at < approvals[key]:
            missing_approval += 1
            group.incomplete = True

        # 只接受业务终态事件，不能把负责人 submit、进度 100 或复盘时间推断成验收时间。
        for row in history:
            if row.operation not in {
                "create",
                "start",
                "progress",
                "block",
                "resume",
                "submit",
                "return",
                "reassign",
                "accept",
                "extend",
                "cancel",
            }:
                raise ValueError("行动操作无效")
            if (row.operation == "accept") != (row.status == "completed") or (
                (row.operation == "cancel") != (row.status == "cancelled")
            ):
                raise ValueError("行动终态与操作不一致")
            if (row.operation in ("accept", "cancel") and row is not history[-1]) or (
                row.operation == "create" and row.version != 1
            ):
                raise ValueError("同一行动存在重复派发或终态后事件")
        last = history[-1]
        done = last.operation == "accept"
        stopped = last.operation == "cancel"
        closed = _day(last.at)
        if start <= first.due_date < end:
            extended += int(any(r.operation == "extend" for r in history))
            if stopped:
                cancelled += 1
            else:
                due += 1
                punctual += int(done and closed <= first.due_date)
                late += int(done and closed > first.due_date)
                open_due += int(not done)

        if not done and not stopped:
            group.incomplete = True
        group.closed_at = max(group.closed_at, closed)
        if not done:
            continue
        history_reviews = observations.pop(action_id, {})
        final = None
        if history_reviews:
            latest = history_reviews[max(history_reviews)]
            if (
                type(latest.action_version) is not int
                or latest.action_version != last.version
                or latest.at < last.at
            ):
                unmatched_reviews += 1
            else:
                final = _review(latest)
        group.accepted += 1
        group.reviewed += int(final is not None)
        if closed >= start:
            accepted += 1
            covered += int(final is not None)
            if final is not None and final.met is not None:
                known += 1
                met += int(final.met)

    # 一轮只计一次。跨窗分批验收时，前期已验收的兄弟行动也必须已复盘，不能只查本窗。
    eligible = [
        group
        for group in rounds.values()
        if not group.incomplete and group.accepted and group.closed_at >= start
    ]
    return {
        **metrics,
        "on_time_acceptance": _rate(punctual, due),
        "extended": extended,
        "cancelled": cancelled,
        "late": late,
        "open_due": open_due,
        "review_coverage": _rate(sum(g.reviewed == g.accepted for g in eligible), len(eligible)),
        "action_review_coverage": _rate(covered, accepted),
        "target_attainment": _rate(met, known),
        "missing_met": covered - known,
        "missing_create": missing_create,
        "missing_approval": missing_approval,
        "unmatched_reviews": unmatched_reviews + len(observations),
    }


def evaluate() -> dict[str, Any]:
    """总验收入口。固定合成数据和独立手算预期，不依赖 pytest、数据库、系统时间或网络。

    检查项数与业务分母分开计；负样例应被正确排除。通过只代表统计规则符合样例，
    不能解释为实际经营改善，也不把失败时的原始明细交给总报告。
    """
    tenant = "synthetic"
    at = datetime(2026, 1, 1, 9, tzinfo=_BEIJING)
    hour = timedelta(hours=1)
    start, end = at.date(), date(2026, 1, 8)
    due = date(2026, 1, 3)
    decisions = [
        Decision(tenant, "m", 2, at, "pending"),
        Decision(tenant, "m", 3, at + hour, "needs_info"),
        Decision(tenant, "m", 4, at + 2 * hour, "draft"),
        Decision(tenant, "m", 5, at + 3 * hour, "pending"),
        Decision(tenant, "m", 6, at + 6 * hour, "approved"),
        Decision(tenant, "other", 2, at, "pending"),
    ]
    # 同轮两次验收：一次准时但经营未达标，另一次延期后完成，另有一项取消。
    actions = [
        ActionEvent(tenant, key, 1, at + 7 * hour, "create", "todo", due, "m", 6) for key in ("a", "b", "c")
    ]
    later = due + timedelta(days=2)
    actions.extend(
        [
            ActionEvent(tenant, "a", 4, at + 48 * hour, "accept", "completed", due, "m", 6),
            ActionEvent(tenant, "b", 2, at + 24 * hour, "extend", "todo", later, "m", 6),
            ActionEvent(tenant, "b", 5, at + 72 * hour, "accept", "completed", later, "m", 6),
            ActionEvent(tenant, "c", 2, at + 24 * hour, "cancel", "cancelled", due, "m", 6),
        ]
    )
    reviews = [
        Review(tenant, "a", 2, at + 49 * hour, 4, "confirmed", False),
        Review(tenant, "b", 1, at + 73 * hour, 5, "pending", True),
        Review(tenant, "b", 2, at + 168 * hour, 5, "confirmed", True),
    ]
    metrics = aggregate(
        tenant_id=tenant,
        start=start,
        end=end,
        decisions=decisions,
        actions=[*reversed(actions), actions[3]],
        reviews=reviews,
    )
    # 同一批事件仅移动观察截止日，第二项复盘随后才生效。正例要能与“永不达标”
    # 或“永远不计轮次覆盖”的错误实现区分；单独校验空分母和必须拒绝的脏批次。
    next_window = aggregate(
        tenant_id=tenant,
        start=start,
        end=end + timedelta(days=1),
        decisions=decisions,
        actions=actions,
        reviews=reviews,
    )
    empty = aggregate(tenant_id=tenant, start=start, end=end, decisions=(), actions=(), reviews=())
    checks = [
        metrics["decision_seconds"] == {"count": 2, "mean": 7200, "median": 7200},
        metrics["approval_rate"] == {"numerator": 1, "denominator": 3, "rate": 0.333333},
        metrics["unresolved"] == 1,
        metrics["on_time_acceptance"] == {"numerator": 1, "denominator": 2, "rate": 0.5},
        metrics["extended"] == 1 and metrics["late"] == 1,
        metrics["cancelled"] == 1,
        metrics["review_coverage"] == {"numerator": 0, "denominator": 1, "rate": 0.0},
        metrics["action_review_coverage"] == {"numerator": 1, "denominator": 2, "rate": 0.5},
        metrics["target_attainment"] == {"numerator": 0, "denominator": 1, "rate": 0.0},
        next_window["review_coverage"] == {"numerator": 1, "denominator": 1, "rate": 1.0},
        next_window["target_attainment"] == {"numerator": 1, "denominator": 2, "rate": 0.5},
        empty["on_time_acceptance"] == {"numerator": 0, "denominator": 0, "rate": None},
    ]
    for invalid in (Decision("foreign", "m", 2, at, "pending"), Decision(tenant, "m", 3, at, "approved")):
        try:
            aggregate(
                tenant_id=tenant,
                start=start,
                end=end,
                decisions=[*decisions, invalid],
                actions=actions,
                reviews=reviews,
            )
        except ValueError:
            checks.append(True)
        else:
            checks.append(False)
    failed = checks.count(False)
    return {"passed": failed == 0, "total": len(checks), "failed": failed, "metrics": metrics}
