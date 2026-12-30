"""复盘用例：一项验收对应一份可修订的观察，确认与写入经验使用同一请求事务。"""

from datetime import date, datetime, UTC
from hashlib import sha256
import json
from typing import Any, Literal

from app.modules.actions.public import accepted_action
from app.modules.matters.public import review_target
from .domain import ReviewError, compare, require, today, validate_period
from .infrastructure import Repository
from .models import ReviewVersion
from .schemas import SaveReview, ResolveReview

Resolution = Literal["confirm", "dismiss"]


def utc(t: datetime) -> datetime:
    # SQLite 测试库回读无时区；生产统一按 UTC 保存，不用宿主机的本地时区。
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def detail(row: ReviewVersion | None) -> dict[str, Any] | None:
    """只回传业务字段，不带请求指纹、原件、其他版本或账户联系方式。"""
    if row is None:
        return None
    return dict(
        **row.data,
        id=row.action_id,
        version=row.version,
        status=row.status,
        created_at=utc(row.created_at),
        updated_at=utc(row.updated_at),
        memory_id=row.memory_id,
        confirmed_by=row.owner_id if row.memory_id else None,
        confirmed_at=utc(row.updated_at) if row.memory_id else None,
    )


class Reviews:
    def __init__(self, repo: Repository):
        self.repo = repo
        self.session, self.actor = repo.session, repo.actor

    def _context(self, identifier: str, *, lock: bool) -> dict[str, Any]:
        """先查行动定位，再取事项锁、行动锁、在职身份锁。所有写入共用本人作用域锁。

        终态行动不能再修改。即便如此也复查定位和身份，避免锁等待期间发生降权。
        读取时只取原批准版本的目标投影，不允许根据别人提供的事项号拼接复盘。
        """
        action = accepted_action(self.session, self.actor, identifier, lock=False)
        target = review_target(self.session, self.actor, action.matter_id, action.matter_version, lock=lock)
        if lock:
            require(
                accepted_action(self.session, self.actor, identifier, lock=True) == action,
                409,
                "action_changed",
                "行动已变化，请刷新后重试",
            )
        return dict(
            action_id=identifier,
            action_version=action.action_version,
            matter_id=action.matter_id,
            matter_version=action.matter_version,
            **target,
        )

    def read(self, identifier: str) -> dict[str, Any]:
        return dict(**self._context(identifier, lock=False), review=detail(self.repo.latest(identifier)))

    def sharing_expiry(self, identifier: str, version: int) -> date:
        """仅出具共享申请资格和期限，不把复盘、个人记忆或原始凭证传给经验库。

        在原决定事务锁内复查当前批准版本及派发人，拒绝用改稿前的旧版或已
        放弃的经验申请发布。共享版另行撰写和审核，不引用可变的私人记忆内容。
        """
        self._context(identifier, lock=True)
        row = self.repo.latest(identifier)
        if not row or row.version != version or row.status != "confirmed":
            raise ReviewError(409, "review_not_confirmed", "请先核对已确认的复盘版本")
        expiry = date.fromisoformat(row.data["valid_until"])
        require(expiry >= today(), 409, "lesson_expired", "经验已过期")
        return expiry

    def write(
        self, identifier: str, body: SaveReview | ResolveReview, operation: Resolution | None = None
    ) -> dict[str, Any]:
        """校验授权后才允许重试；相同请求返回最新版本，不恢复已删除记忆或重复写新记忆。"""
        context = self._context(identifier, lock=True)
        values = body.model_dump(mode="json", exclude={"request_key"})
        digest = sha256(json.dumps([identifier, operation, values], sort_keys=True).encode()).hexdigest()
        # 必须先识别键再读取最新版本。若先读旧稿，另一设备恰好在查键前
        # 提交确认，弱锁数据库就会把旧的「待确认」误当作已确认请求的成功回执。
        if self.repo.replay(body.request_key, digest):
            return dict(**context, review=detail(self.repo.latest(identifier)))
        previous = self.repo.latest(identifier)
        require(
            body.version == (previous.version if previous else 0),
            409,
            "review_changed",
            "复盘版本已变化，请刷新核对",
        )
        require(
            previous is None or previous.status == "pending",
            409,
            "review_closed",
            "此复盘已处理，不能再次修改",
        )
        memory_id = None
        if isinstance(body, SaveReview):
            require(body.action_version == context["action_version"], 409, "action_changed", "请核对验收版本")
            validate_period(body.period_start, body.period_end, body.valid_until)
            data = body.model_dump(mode="json", exclude={"version", "request_key", "action_version"})
            data["variance"], data["met"] = compare(body.target, body.actual, body.direction)
            status = "pending"
        else:
            require(body.confirmed, 422, "confirmation_required", "请明确确认本次经验处理")
            if previous is None or operation is None:
                raise ValueError("复盘处理缺少原稿或操作")
            data = previous.data
            status = "dismissed"
            if operation == "confirm":
                # 本次确认针对所见版本。不能在确认请求里夹带改稿内容，不能确认已过期草案。
                # 只将人填写的经验和适用条件交给个人工作区，不外发经营数据、验收凭证。
                from app.modules.workspace.review_memory import save_review_memory

                expiry = date.fromisoformat(data["valid_until"])
                require(expiry >= today(), 409, "lesson_expired", "经验已过期，请先修改有效期并重新核对")
                memory_id = save_review_memory(
                    self.session,
                    self.actor,
                    review_id=identifier,
                    lesson=data["lesson"],
                    conditions=data["conditions"],
                    valid_until=expiry,
                )
                status = "confirmed"
        stamp = datetime.now(UTC)
        row = ReviewVersion(
            action_id=identifier,
            action_version=context["action_version"],
            tenant_id=self.actor.tenant_id,
            owner_id=self.actor.user_id,
            version=body.version + 1,
            created_at=previous.created_at if previous else stamp,
            updated_at=stamp,
            status=status,
            data=data,
            request_key=body.request_key,
            digest=digest,
            memory_id=memory_id,
        )
        self.repo.append(row)
        return dict(**context, review=detail(row))
