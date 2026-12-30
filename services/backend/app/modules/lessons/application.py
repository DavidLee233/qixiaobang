"""企业经验业务编排。一次操作一个事务；写入前锁定并重验身份，重试绝不返回历史权限下的快照。"""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4
import json
from typing import Any
from app.modules.reviews.public import sharing_expiry
from .domain import View, require, today, transition
from .infrastructure import Repository
from .models import Publication
from .schemas import Submit, Handle, Assign


def fingerprint(body: Submit | Handle, identifier: str = "") -> str:
    values = body.model_dump(exclude={"request_key"})
    return sha256(json.dumps([identifier, values], sort_keys=True).encode()).hexdigest()


def effective(row: Publication) -> str:
    # 到期直接以北京自然日失效，不依赖调度器及时运行；保留驳回和撤销事实。
    if row.status in {"published", "pending"} and row.valid_until < today():
        return "expired"
    return row.status


class Lessons:
    def __init__(self, repo: Repository):
        self.repo, self.actor = repo, repo.actor
        self.admin = self.actor.role == "admin"

    def members(self, body: Assign | None = None) -> dict[str, Any]:
        if body:
            self.repo.assign(body.id, body.department, body.version)
        else:
            self.repo.authorize(admin=True)
        return {"items": self.repo.directory()}

    def project(self, rows: list[Publication]) -> list[dict[str, Any]]:
        """白名单投影：不返回私有复盘定位、作者编号、审核员编号、凭证或复用人。"""
        counts, used, notes = self.repo.related(rows)
        result = []
        for row in rows:
            owner = row.owner_id == self.actor.user_id
            status = effective(row)
            result.append(
                dict(
                    id=row.id,
                    version=row.version,
                    title=row.title,
                    lesson=row.lesson,
                    conditions=row.conditions,
                    department=row.department,
                    valid_until=row.valid_until,
                    status=status,
                    is_owner=owner,
                    can_audit=self.admin and not owner and status == "pending",
                    can_revoke=(owner or self.admin) and status in {"pending", "published"},
                    note=notes.get((row.id, row.version), ""),
                    reuse_count=counts.get(row.id, 0),
                    reused=row.id in used,
                )
            )
        return result

    def listing(self, view: View, page: int, size: int, q: str) -> dict[str, Any]:
        self.repo.authorize(admin=view == "audit")
        require("\x00" not in q, 422, "invalid_query", "请核对搜索内容")
        rows, total = self.repo.page(view, page, size, q.strip())
        return dict(items=self.project(rows), total=total, page=page, page_size=size)

    def read(self, identifier: str) -> dict[str, Any]:
        self.repo.authorize()
        return self.project([self.repo.get(identifier)])[0]

    def submit(self, body: Submit) -> dict[str, Any]:
        """只从复盘取得申请资格及期限。新复制内容、授权范围均由本人逐项确认。"""
        self.repo.authorize(admin=True)
        expiry = sharing_expiry(self.repo.session, self.actor, body.action_id, body.review_version)
        digest = fingerprint(body)
        prior = self.repo.replay(body.request_key, digest)
        if prior:
            return self.read(prior)
        require(
            self.repo.department_exists(body.department),
            422,
            "unknown_department",
            "请先给在职成员分配目标部门",
        )
        row = Publication(
            id=str(uuid4()),
            tenant_id=self.actor.tenant_id,
            owner_id=self.actor.user_id,
            action_id=body.action_id,
            active_action=body.action_id,
            review_version=body.review_version,
            title=body.title,
            lesson=body.lesson,
            conditions=body.conditions,
            department=body.department,
            valid_until=expiry,
            status="pending",
            updated_at=datetime.now(UTC),
        )
        self.repo.persist(row)
        self.repo.record(row, "submit", "", body.request_key, digest)
        return self.project([row])[0]

    def handle(self, identifier: str, body: Handle) -> dict[str, Any]:
        """先锁再读。撤销与复用在同一条目上串行化，部门调整与复用在使用人上互斥。"""
        op = body.operation
        self.repo.lock("lesson", identifier)
        if op == "reuse":
            self.repo.lock("member", self.actor.user_id)
        self.repo.authorize(write=True)
        digest = fingerprint(body, identifier)
        prior = self.repo.replay(body.request_key, digest)
        row = self.repo.get(identifier)
        if prior:
            return self.project([row])[0]
        require(body.version == row.version, 409, "lesson_changed", "经验已更新，请刷新后重新核对")
        status = transition(
            op,
            effective(row),
            owner=row.owner_id == self.actor.user_id,
            admin=self.admin,
            in_scope=op == "reuse" and self.repo.in_scope(identifier),
        )
        if op == "approve":
            require(
                self.repo.department_exists(row.department), 409, "department_missing", "目标部门已无在职成员"
            )
        if op != "reuse":
            row.status = status
            row.updated_at = datetime.now(UTC)
            if status in ("rejected", "revoked"):
                row.active_action = None
            self.repo.persist(row)
        self.repo.record(row, op, body.note, body.request_key, digest)
        return self.project([row])[0]
