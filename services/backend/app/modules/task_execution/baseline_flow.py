"""基线应用协调：本人锁内判断/写入，与成果、事件、账务和提醒同事务。

只在可靠用量及原授权仍有效时推进，失败、取消、未知和回滚均不能吞掉变化。
历史证据通过执行公开用例重新验源，不跨模块读取工作区私表；IO仍在事务外。
"""

from collections import Counter
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .baseline import Fact, compare, extract, validate
from .domain import ExecutionError, Run, Snapshot, digest
from .ports import Store


def scope(snapshot: Snapshot, run: Run) -> str:
    """不把本轮网页UUID/抓取时间或私有背景版本混入跨周期口径。"""
    return digest(["baseline-v1", snapshot.consent_stamp, snapshot.policy_stamp, run.dedupe_scope])


def judge(
    snapshot: Snapshot,
    payload: dict[str, Any],
    run: Run,
    store: Store,
    verify: Callable[[str], None],
    *,
    usage_known: bool,
) -> dict[str, Any]:
    """有界批次先汇总同口径冲突，再确定性选择最新同值证据，避免顺序污染。"""
    validate(snapshot, payload)
    suppressed: Counter[str] = Counter()
    grouped: dict[str, list[Fact]] = {}
    for row in payload["observations"]:
        fact, rejected = extract(snapshot, row)
        if rejected:
            suppressed[rejected] += 1
        elif fact is not None:
            grouped.setdefault(fact.key, []).append(fact)
    stats = {"observed": len(payload["observations"]), "created": 0, "advanced": 0, "unchanged": 0}
    accepted: list[dict[str, Any]] = []
    namespace = scope(snapshot, run)
    for key, facts in sorted(grouped.items()):
        if len({fact.number for fact in facts}) > 1:
            suppressed["conflicting_observation"] += len(facts)
            continue
        fact = max(facts, key=lambda f: (datetime.fromisoformat(f.observed_at), f.source_id, f.quote))
        if not usage_known:
            suppressed["usage_unverified"] += len(facts)
            continue
        previous = store.baseline(namespace, key)
        if previous is not None:
            try:
                verify(previous["task_id"])
            except ExecutionError:
                # 只有固定业务拒绝表示历史已失效；数据库故障必须回滚，不能误删。
                store.forget_baseline(namespace, key)
                previous = None
        old = None if previous is None else Fact(**previous["data"])
        decision = "baseline_created" if old is None else compare(old, fact)
        if decision in {"older_observation", "conflicting_observation"}:
            suppressed[decision] += len(facts)
            continue
        if old is None or datetime.fromisoformat(fact.observed_at) > datetime.fromisoformat(old.observed_at):
            if not store.save_baseline(namespace, key, run.id, fact.data()):
                suppressed["baseline_capacity_reached"] += len(facts)
                continue
        if decision != "fact_changed":
            suppressed[decision] += len(facts)
            stats["created" if old is None else "unchanged"] += 1
            continue
        assert old is not None and previous is not None
        stats["advanced"] += 1
        accepted.append(
            {
                "event_key": digest([namespace, key, old.value, fact.value, fact.observed_at]),
                "summary": f"{fact.subject} · {fact.metric}（{fact.period}）：{old.value} → {fact.value} {fact.unit}",
                "source_ids": [fact.source_id],
                "context_ids": [],
                "change_type": "fact_change",
                "quotes": [{"source_id": fact.source_id, "text": fact.quote}],
                "before": old.value,
                "after": fact.value,
                "comparison": {
                    "subject": fact.subject,
                    "metric": fact.metric,
                    "period": fact.period,
                    "unit": fact.unit,
                    "publisher": fact.publisher,
                    "previous_task_id": previous["task_id"],
                    "previous_observed_at": old.observed_at,
                    "current_observed_at": fact.observed_at,
                },
            }
        )
    return {
        "no_update": not accepted,
        "items": accepted,
        "judgment": {
            "rule_version": "baseline-v1",
            "considered": len(payload["observations"]),
            "accepted": len(accepted),
            "suppressed": dict(suppressed),
            "baseline": stats,
            "context_sources": [
                item.metadata(f"c{i}") for i, item in enumerate(snapshot.intelligence_context, 1)
            ],
        },
    }
