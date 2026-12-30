"""事项公开端口：仅在调用方已有身份上下文和事务内运行。"""

from sqlalchemy import delete
from sqlalchemy.orm import Session
from app.core import Principal
from .domain import require
from .infrastructure import Repository
from .models import Matter, Revision, Link
from typing import Any


def create_draft(session: Session, actor: Principal, card: dict[str, Any]) -> str:
    """由其他业务域在本事务中生成本人草稿；调用方负责业务幂等，不能代为提交或批准。"""
    from uuid import uuid4
    from .application import Matters
    from .schemas import Create

    body = Create.model_validate({"request_key": str(uuid4()), "card": card})
    return str(Matters(Repository(session, actor)).write("create", None, body)["id"])


def owned_states(session: Session, actor: Principal, ids: list[str]) -> dict[str, tuple[int, str]]:
    """用一次限定作者的查询提取关联状态，不转交卡片正文、来源或他人的审批权限。"""
    if not ids:
        return {}
    repo = Repository(session, actor)
    stmt = repo.visible().where(Matter.owner_id == actor.user_id, Matter.id.in_(ids))
    return {row.id: (row.version, row.status) for row in session.scalars(stmt)}


def require_approved(
    session: Session, actor: Principal, identifier: str, version: int, *, lock: bool
) -> None:
    """仅允许批准人把当前获批版本派发为行动，不向行动模块提供决策卡或来源。

    候选人查询只读；正式派发在同一事务内先取与修订共用的锁，再重新鉴权。
    修订后即使审批人仍记得旧编号，也不能以过去的决定发起新行动。
    """
    repo = Repository(session, actor)
    if lock:
        repo.lock_decision(identifier)
    row = repo.get(identifier)
    require(actor.role == "admin", 403, "not_dispatcher", "请由本次决定的批准人派发")
    require(row.version == version, 409, "version_conflict", "决策版本已变化，请重新核对")
    require(row.status == "approved", 409, "not_approved", "仅已批准的决策可派发行动")
    require(row.approver_id == actor.user_id, 403, "not_dispatcher", "请由本次决定的批准人派发")


def review_target(
    session: Session, actor: Principal, identifier: str, version: int, *, lock: bool
) -> dict[str, str]:
    """只交付原批准快照中的目标、指标和方案名。旧派工不构成原卡的永久授权。

    即使原批准人再度获邀，也不能拿新方案复盘旧版行动。写入持事项事务锁至经验
    入库结束；原批准快照缺失时拒绝复盘，不用最新草稿或用户自填目标冒充原决定。
    """
    require_approved(session, actor, identifier, version, lock=lock)
    repo = Repository(session, actor)
    snapshot = repo.snapshot(repo.get(identifier), version)
    option = next(
        (
            item["name"]
            for item in snapshot.card.get("options", [])
            if item["id"] == snapshot.selected_option_id
        ),
        None,
    )
    require(
        bool(option and snapshot.card.get("goal") and snapshot.card.get("metric")),
        409,
        "target_incomplete",
        "原批准记录缺少目标、指标或采纳方案",
    )
    return {"goal": snapshot.card["goal"], "metric": snapshot.card["metric"], "option_name": str(option)}


def clear_owned(session: Session, actor: Principal) -> int:
    """只删除本人发起的事项；在其他人的事项上做过的决定仍属于原事项的历史。

    生产库由复合外键级联清理历史及关联，运行账号不能直接改写版本。
    合成 SQLite 库可能未开启外键，显式清子表以保持相同清理语义。
    """
    if session.get_bind().dialect.name == "sqlite":
        for table in (Revision, Link):
            session.execute(
                delete(table).where(table.tenant_id == actor.tenant_id, table.owner_id == actor.user_id)
            )
    else:
        # 注销清理也要和批准、派发、复盘互斥。本人作用域锁禁止并发新建；
        # 按固定顺序锁定，避免多事项清理时出现锁顺序反转。
        repo = Repository(session, actor)
        for identifier in session.scalars(
            repo.visible()
            .where(Matter.owner_id == actor.user_id)
            .with_only_columns(Matter.id)
            .order_by(Matter.id)
        ):
            repo.lock_decision(identifier)
    result = session.execute(
        delete(Matter)
        .where(Matter.tenant_id == actor.tenant_id, Matter.owner_id == actor.user_id)
        .returning(Matter.id)
    )
    return len(result.all())
