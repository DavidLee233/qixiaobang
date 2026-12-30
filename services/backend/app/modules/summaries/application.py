"""综合复盘用例。按整轮派工核对事实，人的综合判断与每项行动的指标分开保存。"""

from datetime import UTC, datetime
from typing import Any

from app.modules.actions.summary_port import dispatched_actions
from app.modules.matters.public import review_target
from app.modules.reviews.domain import compare, today
from app.modules.reviews.summary_port import review_metrics
from .domain import counts, fingerprint, require
from .infrastructure import Repository
from .models import SummaryVersion
from .schemas import SaveSummary


class Summaries:
    def __init__(self, repo: Repository):
        self.repo = repo
        self.session, self.actor = repo.session, repo.actor

    def _context(self, identifier: str, version: int, *, writing: bool) -> dict[str, Any]:
        """与派发、修订和单项复盘共用事项事务锁，避免多条查询拼成不存在的批准轮次。

        POST 先由请求身份依赖锁住本人工作区。GET 也要在核实授权后读取同轮清单、
        单项复盘和评价；不创建记录。即使只是重放请求，也不能跳过当前授权检查。
        """
        target = review_target(self.session, self.actor, identifier, version, lock=True)
        actions = dispatched_actions(self.session, self.actor, identifier, version, lock=writing)
        completed = {a.action_id: a.version for a in actions if a.status == "completed"}
        reviews = review_metrics(self.session, self.actor, completed)
        items = [
            dict(
                action_id=a.action_id,
                title=a.title,
                status=a.status,
                progress=a.progress,
                review=reviews.get(a.action_id),
            )
            for a in actions
        ]
        # 纳入不外显的行动版本，防止进度不变但事件已更新。评价自身另有版本，
        # 不进入快照，否则每次成功评价都会立即把自己标记为过时。
        snapshot = fingerprint(
            [
                self.actor.tenant_id,
                self.actor.user_id,
                identifier,
                version,
                target,
                [a.version for a in actions],
                items,
            ]
        )
        return dict(
            matter_id=identifier,
            matter_version=version,
            **target,
            snapshot=snapshot,
            items=items,
            **counts(items),
        )

    @staticmethod
    def _detail(context: dict[str, Any], row: SummaryVersion | None) -> dict[str, Any]:
        """旧评价只标出依据已变化，不用新行动的实绩重算或覆盖原先的人工结论。"""
        evaluation = (
            None
            if row is None
            else dict(**row.data, version=row.version, stale=row.snapshot != context["snapshot"])
        )
        return dict(**context, evaluation=evaluation)

    def read(self, identifier: str, version: int) -> dict[str, Any]:
        context = self._context(identifier, version, writing=False)
        return self._detail(context, self.repo.latest(identifier, version))

    def write(self, identifier: str, body: SaveSummary) -> dict[str, Any]:
        """同键同意图返回当前有权查看的最新结果。新请求需同时匹配原评价版本与事实快照。"""
        context = self._context(identifier, body.matter_version, writing=True)
        values = body.model_dump(mode="json", exclude={"request_key"})
        digest = fingerprint([identifier, values])
        replay = self.repo.replay(body.request_key, digest)
        previous = self.repo.latest(identifier, body.matter_version)
        if replay:
            return self._detail(context, previous)
        require(body.confirmed, 422, "confirmation_required", "请明确确认本次综合评价")
        require(
            body.period_start <= body.period_end <= today(),
            422,
            "invalid_period",
            "请核对起止日期，复盘期间不能晚于北京时间今天",
        )
        require(
            body.version == (previous.version if previous else 0),
            409,
            "summary_changed",
            "综合评价版本已变化，请刷新核对",
        )
        require(body.snapshot == context["snapshot"], 409, "snapshot_changed", "行动或复盘已变化，请刷新核对")
        active = context["total"] - context["cancelled"]
        require(active >= 2, 409, "too_few_actions", "综合评价至少需要两项未取消的行动")
        require(context["reviewed"] == active, 409, "reviews_incomplete", "请先完成全部未取消行动的复盘处理")

        # 只计算同一整体指标的差值；不同单位、目标方向和周期的行动不能相加。
        data = body.model_dump(
            mode="json", exclude={"request_key", "confirmed", "version", "matter_version", "snapshot"}
        )
        data["variance"], data["met"] = compare(body.target, body.actual, body.direction)
        row = SummaryVersion(
            matter_id=identifier,
            matter_version=body.matter_version,
            version=body.version + 1,
            tenant_id=self.actor.tenant_id,
            owner_id=self.actor.user_id,
            snapshot=body.snapshot,
            data=data,
            created_at=datetime.now(UTC),
            request_key=body.request_key,
            digest=digest,
        )
        self.repo.append(row)
        return self._detail(context, row)
