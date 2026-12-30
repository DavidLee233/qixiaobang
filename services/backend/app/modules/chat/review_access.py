"""提供给运营核对用例的最小问答门面；SQL只在本模块内访问问答私表。

跨主体切换仅用于已通过平台权限校验的结案流程，目标从既有任务读取而非客户端
指定。始终恢复事务局部 RLS 设置，不将权限留给连接池下一位用户。固定锁序仍
为目标本人 workspace scope → 原 UTC 日额度 → 商业账户；不加载任何正文/Key。
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.model_admin.public import platform_scope
from app.modules.workspace.public import ChatAccess
from .domain import require
from .execution import ExecutionRepository
from .models import ChatExecution
from .policy import points_for


@contextmanager
def owner_scope(session: Session, actor: Principal) -> Iterator[None]:
    pg = session.get_bind().dialect.name == "postgresql"
    keys = ("qxb.tenant", "qxb.user", "qxb.role")
    previous = (
        {key: session.scalar(text("SELECT current_setting(:key,true)"), {"key": key}) for key in keys}
        if pg
        else {}
    )
    if pg:
        for key, value in zip(keys, (actor.tenant_id, actor.user_id, actor.role), strict=True):
            session.execute(text("SELECT set_config(:key,:value,true)"), {"key": key, "value": value})
    try:
        yield
    finally:
        if pg and session.is_active:
            for key in keys:
                session.execute(
                    text("SELECT set_config(:key,:value,true)"), {"key": key, "value": previous[key] or ""}
                )


class ReviewAccess:
    def __init__(self, session: Session):
        self.session = session

    def target(self, run_id: str) -> Principal:
        with platform_scope(self.session):
            pair = self.session.execute(
                select(ChatExecution.owner_id, ChatExecution.tenant_id).where(ChatExecution.run_id == run_id)
            ).first()
        require(pair is not None, 404, "USAGE_REVIEW_NOT_FOUND", "核对任务不存在")
        assert pair is not None
        return Principal(pair.owner_id, pair.tenant_id, "member")

    def pending(self, offset: int, limit: int) -> list[dict[str, Any]]:
        # 只读平台追加 SELECT 策略；不读取用户 ChatRun.answer 或完整 snapshot。
        with platform_scope(self.session):
            rows = self.session.scalars(
                select(ChatExecution)
                .where(ChatExecution.usage_state == "review")
                .order_by(ChatExecution.created_at, ChatExecution.run_id)
                .offset(offset)
                .limit(limit)
            )
            result = []
            for row in rows:
                result.append(
                    {
                        "run_id": row.run_id,
                        "tenant_id": row.tenant_id,
                        "owner_id": row.owner_id,
                        "quota_day": row.quota_day,
                        "input_tokens": row.input_tokens,
                        "output_tokens": row.output_tokens,
                        "reserved_points": row.snapshot["reserved_points"],
                        "created_at": row.created_at,
                    }
                )
            return result

    def lock_owner(self, actor: Principal) -> None:
        # 撤回或注销后仍须按已有义务核对账务；绝不因此重新处理私人正文。
        ChatAccess(self.session, actor).store.lock()

    def details(self, actor: Principal, run_id: str) -> dict[str, Any]:
        repository = ExecutionRepository(self.session, actor)
        row, item = repository.runs.get(run_id), repository.execution(run_id)
        require(item is not None, 404, "USAGE_REVIEW_NOT_FOUND", "核对任务不存在")
        assert item is not None
        return {
            "run_id": run_id,
            "version": row["version"],
            "status": row["status"],
            "state": item.usage_state,
            "quota_day": item.quota_day,
            "input_tokens": item.input_tokens,
            "output_tokens": item.output_tokens,
            "reserved_tokens": item.reserved_tokens,
            "reserved_points": item.snapshot["reserved_points"],
            "tokens_per_point": item.snapshot["tokens_per_point"],
            "pricing_version": item.snapshot["pricing_version"],
        }

    def close(
        self, actor: Principal, run_id: str, version: int, action: str, incoming: int, outgoing: int
    ) -> dict[str, Any]:
        """只接受权威人工用量，版本/待核对条件不满足整事务失败；不重发或补答案。

        超额结算显式由平台承担预留以外帮豆，真实 tokens 全量进入原日技术计数，
        两种数值分别留审计。不能把超额静默截断为“实际用量”或透支客户余额。
        """
        repo = ExecutionRepository(self.session, actor)
        row, item = repo.runs.get(run_id), repo.execution(run_id)
        require(
            item is not None
            and row["version"] == version
            and row["status"] == "unknown"
            and item.usage_state == "review",
            409,
            "USAGE_REVIEW_CONFLICT",
            "任务已变化或已结案，请刷新核对",
        )
        assert item is not None
        total = incoming + outgoing
        actual_points = points_for(total, int(item.snapshot["tokens_per_point"]))
        reserved = int(item.snapshot["reserved_points"])
        require(action != "release" or total == 0, 422, "USAGE_REVIEW_INVALID", "未确认零用量不能释放")
        require(
            action != "settle" or actual_points <= reserved,
            409,
            "USAGE_REVIEW_EXCEEDS_HOLD",
            "核实用量超过预留，请明确选择平台承担超额后结案",
        )
        require(
            action != "settle_capped" or actual_points > reserved,
            422,
            "USAGE_REVIEW_NO_EXCESS",
            "没有超额，无需选择平台承担",
        )
        charged = min(actual_points, reserved)
        with platform_scope(self.session):
            quota = repo.quota(item.quota_day)
            require(
                quota.review_count > 0 and quota.reserved_tokens >= item.reserved_tokens,
                409,
                "USAGE_REVIEW_INCONSISTENT",
                "额度记录不一致，未执行任何结算，请联系维护人员",
            )
            quota.reserved_tokens -= item.reserved_tokens
            quota.used_tokens += total
            quota.review_count -= 1
            self.session.flush()
        repo.budget.finish(run_id, item.budget_id, charged)
        item.input_tokens, item.output_tokens = incoming, outgoing
        item.settled_points, item.usage_state = charged, "settled" if charged else "released"
        # 费用结案不恢复未知答案，也不把原始请求改回 queued/completed。
        updated = repo.runs.transition(run_id, "failed", "usage_reconciled_no_answer")
        self.session.flush()
        return {
            "run_id": run_id,
            "tenant_id": actor.tenant_id,
            "owner_id": actor.user_id,
            "version_before": version,
            "version_after": updated["version"],
            "quota_day": item.quota_day,
            "input_tokens": incoming,
            "output_tokens": outgoing,
            "actual_points": actual_points,
            "charged_points": charged,
            "waived_points": actual_points - charged,
            "released_points": reserved - charged,
            "state": item.usage_state,
            "pricing_version": item.snapshot["pricing_version"],
        }
