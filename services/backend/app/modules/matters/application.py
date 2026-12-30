"""经营事项用例。所有写操作共用请求事务，任何校验失败由 db 依赖回滚。

提交共享的是作者明确填写的卡片快照，并非原件授权。决定只作用于这份快照，
不会读取他人的来源、调模型、生成行动任务或授权扣费。
"""

from datetime import datetime, UTC
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4

from app.core import Principal
from app.modules.workspace.matter_sources import validate_sources
from .domain import can_decide, check_options, ready, require
from .infrastructure import Repository
from .models import Matter, Revision
from .schemas import Change, Create, Decide, Edit, Submit


def utc(t: datetime) -> datetime:
    # 本地 SQLite 合成库不保留时区；服务端统一以 UTC 写入。
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class Matters:
    def __init__(self, repo: Repository):
        self.repo = repo
        self.actor: Principal = repo.actor

    def approvers(self) -> dict[str, Any]:
        # 不公开登录标识；末端界面应核对编号后再共享。
        return {
            "items": [
                {"id": uid, "label": f"企业管理员 · {uid[:8]}", "is_self": uid == self.actor.user_id}
                for uid in self.repo.administrators()
            ]
        }

    def summary(self, row: Matter) -> dict[str, Any]:
        a = self.actor
        return {
            "id": row.id,
            "title": row.title,
            "version": row.version,
            "status": row.status,
            "updated_at": utc(row.updated_at),
            "is_owner": row.owner_id == a.user_id,
            "can_decide": can_decide(row.status, row.approver_id, a.user_id, a.role),
        }

    def listing(self, page: int, size: int, kind: str | None, source: str | None) -> dict[str, Any]:
        require((kind is None) == (source is None), 422, "source_pair", "请同时指定来源类型和编号")
        rows, total = self.repo.page(page, size, kind, source)
        return {"items": [self.summary(r) for r in rows], "page": page, "page_size": size, "total": total}

    def read(self, identifier: str, version: int | None = None) -> dict[str, Any]:
        """先以当前身份限定可见事项，历史版本也不能绕开本轮授权。"""
        return self.detail(self.repo.get(identifier), version)

    def detail(self, row: Matter, version: int | None = None) -> dict[str, Any]:
        snapshot = self.repo.snapshot(row, version if version is not None else row.version)
        data = self.summary(row)
        history = self.repo.history(row)
        for event in history:
            event["at"] = utc(event["at"])
        data.update(
            title=snapshot.card["title"],
            card={**snapshot.card, "sources": self.repo.links(row, snapshot.card_version)},
            status=snapshot.status,
            updated_at=utc(snapshot.at),
            version=snapshot.version,
            approver_id=snapshot.approver_id,
            reason=snapshot.reason,
            selected_option_id=snapshot.selected_option_id,
            history=history,
        )
        if version is not None:
            data["can_decide"] = False
        return data

    def write(self, action: str, identifier: str | None, body: Create | Change) -> dict[str, Any]:
        # 摘要覆盖操作种类、事项、期望版本与全部规范化输入。先认重试，再认版本，
        # 保证提交成功但响应丢失的重试不会二次批准，换用旧键改选方案也不能成功。
        a = self.actor
        fingerprint = sha256(
            json.dumps([action, identifier, body.model_dump()], sort_keys=True).encode()
        ).hexdigest()
        previous = self.repo.replay(body.request_key, fingerprint)
        if previous is not None:
            return self.detail(previous)
        links: list[dict[str, Any]] = []
        reason = selected = None
        if isinstance(body, Create):
            row = Matter(id=str(uuid4()), tenant_id=a.tenant_id, owner_id=a.user_id, version=1)
        else:
            assert identifier is not None
            row = self.repo.get(identifier, lock=True)
            if isinstance(body, Decide):
                require(
                    a.role == "admin" and row.approver_id == a.user_id,
                    403,
                    "not_assigned",
                    "仅指定决策人可处理",
                )
            else:
                require(row.owner_id == a.user_id, 403, "not_owner", "仅事项发起人可修改")
            require(row.version == body.version, 409, "version_conflict", "事项已更新，请刷新后重新核对")
            # 在验证完成前不修改主行，避免 ORM 自动 flush 提前改变共享权限。
        if isinstance(body, (Create, Edit)):
            require(isinstance(body, Create) or row.status != "pending", 409, "pending", "请先撤回待确认事项")
            card = body.card.model_dump()
            check_options(card["options"])
            links = card.pop("sources")
            validate_sources(self.repo.session, a, links)
            row.version = 1 if isinstance(body, Create) else row.version + 1
            row.card_version = row.version
            row.status = "draft"
            row.approver_id = None
            row.shared_from = None
            row.title = card["title"]

        else:
            card = self.repo.snapshot(row, row.version).card
            if isinstance(body, Submit):
                require(row.status == "draft", 409, "not_draft", "请先将事项修订为草稿")
                ready(card)
                validate_sources(self.repo.session, a, self.repo.links(row, row.card_version))
                require(
                    bool(self.repo.administrators(body.approver_id)),
                    422,
                    "invalid_approver",
                    "请选择有效的本企业决策人",
                )
                row.approver_id = body.approver_id
                row.shared_from = row.version + 1
                row.status = "pending"
            elif isinstance(body, Decide):
                require(
                    can_decide(row.status, row.approver_id, a.user_id, a.role),
                    409,
                    "already_decided",
                    "该事项已处理或已撤回",
                )
                require(bool(self.repo.administrators(a.user_id)), 403, "not_assigned", "当前决策权限已失效")
                selected = body.selected_option_id
                require(
                    selected is None or selected in {o["id"] for o in card["options"]},
                    422,
                    "invalid_option",
                    "请选择本次提交中的方案",
                )
                reason = body.reason
                row.status = body.outcome
            else:
                require(row.status == "pending", 409, "not_pending", "仅待确认事项可撤回")
                row.approver_id = None
                row.shared_from = None
                row.status = "draft"
            row.version += 1

        row.updated_at = datetime.now(UTC)
        self.repo.record(
            row,
            Revision(
                matter_id=row.id,
                tenant_id=a.tenant_id,
                owner_id=row.owner_id,
                actor_id=a.user_id,
                at=row.updated_at,
                status=row.status,
                version=row.version,
                approver_id=row.approver_id,
                card=card,
                card_version=row.card_version,
                selected_option_id=selected,
                reason=reason,
                request_key=body.request_key,
                digest=fingerprint,
            ),
            links,
        )
        return self.detail(row)
