"""经营行动用例。所有变更沿用请求事务，本模块不提交事务、不生成 AI 结论或发起外部调用。"""

from datetime import UTC, date, datetime
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4

from app.modules.matters.public import require_approved
from app.modules.commerce.public import bind_document, read_proof

from .domain import ActionError, Deadline, require, today, transition
from .infrastructure import Repository
from .models import Action, ActionEvent, ActionProof
from .schemas import ActionUpdate, Dispatch


def stamp(value: datetime) -> datetime:
    # SQLite 合成环境读回时间不带偏移；写入统一为 UTC。
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def label(identifier: str) -> str:
    # 仅提供企业内核对编号，不把手机号、邮箱、登录名等个人身份带到行动中心。
    code = f"{identifier[:8]}·{identifier[-4:]}" if len(identifier) >= 13 else identifier
    return f"成员 · {code}"


def fingerprint(parts: list[Any]) -> str:
    return sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Actions:
    def __init__(self, repo: Repository):
        self.repo = repo
        self.actor = repo.actor

    def assignees(self, matter_id: str, version: int) -> dict[str, Any]:
        """候选名单只供当前批准人选择；读取不锁定派工资格。"""
        require_approved(self.repo.session, self.actor, matter_id, version, lock=False)
        return {
            "items": [
                {"id": uid, "label": label(uid), "is_self": uid == self.actor.user_id}
                for uid in self.repo.members()
            ]
        }

    def dispatcher(self, row: Action) -> bool:
        return row.dispatcher_id == self.actor.user_id and self.actor.role == "admin"

    def successors(self, identifier: str) -> dict[str, Any]:
        """交接已经派出的工作不依赖原始决策卡仍处于批准状态。"""
        row = self.repo.get(identifier)
        require(self.dispatcher(row), 403, "dispatcher_required", "仅原派发管理员可以转派")
        require(row.status not in ("completed", "cancelled"), 409, "action_closed", "已结束的行动不能转派")
        return {
            "items": [
                {"id": uid, "label": label(uid), "is_self": uid == self.actor.user_id}
                for uid in self.repo.members()
                if uid != row.assignee_id
            ]
        }

    def download(self, identifier: str, version: int) -> tuple[str, bytes]:
        """下载只认提交事件，不认客户端文件编号。与转派串行；验明摘要才返回字节。"""
        row = self.repo.get(identifier, lock=True)
        p = self.repo.proofs(row, version).get(version)
        missing = ActionError(404, "proof_unavailable", "附件已失效或无权查看，请刷新并核对原文件")
        if p is None:
            raise missing
        result = read_proof(self.repo.session, self.actor, row.id, version, p.owner_id, p.file_id)
        if (
            not result
            or result.digest != p.sha256
            or len(result.content) != p.size_bytes
            or result.name != p.name
        ):
            raise missing
        return p.name, result.content

    def summary(self, row: Action, day: date, active: set[str]) -> dict[str, Any]:
        days = max(0, (day - row.due_date).days) if row.status not in ("completed", "cancelled") else 0
        return dict(
            id=row.id,
            title=row.title,
            matter_id=row.matter_id,
            matter_version=row.matter_version,
            assignee_id=row.assignee_id,
            assignee_label=label(row.assignee_id),
            dispatcher_id=row.dispatcher_id,
            due_date=row.due_date,
            status=row.status,
            progress=row.progress,
            version=row.version,
            updated_at=stamp(row.updated_at),
            overdue=days > 0,
            overdue_days=days,
            assignee_active=row.assignee_id in active,
            is_assignee=row.assignee_id == self.actor.user_id,
            is_dispatcher=self.dispatcher(row),
        )

    def listing(
        self,
        page: int,
        size: int,
        matter_id: str | None,
        status: str | None,
        deadline: Deadline | None = None,
    ) -> dict[str, Any]:
        day = today()
        rows, total = self.repo.page(page, size, matter_id, status, day, deadline)
        active = self.repo.active_ids(rows)
        return dict(
            items=[self.summary(row, day, active) for row in rows], page=page, page_size=size, total=total
        )

    def read(self, identifier: str) -> dict[str, Any]:
        return self.detail(self.repo.get(identifier))

    def detail(self, row: Action) -> dict[str, Any]:
        # 退回补交也保留每次凭证；最新凭证仅表示最近一次提交，并非验收通过。
        proofs = self.repo.proofs(row)
        history = [
            dict(
                previous_assignee_id=e.previous_assignee_id,
                new_assignee_id=e.new_assignee_id,
                attachment=dict(name=p.name, size_bytes=p.size_bytes, sha256=p.sha256)
                if (p := proofs.get(e.version))
                else None,
                version=e.version,
                operation=e.operation,
                actor_id=e.actor_id,
                at=stamp(e.at),
                note=e.note,
                evidence=e.evidence,
                status=e.status,
                progress=e.progress,
                due_date=e.due_date,
            )
            for e in self.repo.history(row)
        ]
        evidence = next((e["evidence"] for e in history if e["operation"] == "submit"), None)
        return dict(
            **self.summary(row, today(), self.repo.active_ids([row])),
            criteria=row.criteria,
            evidence=evidence,
            history=history,
        )

    def dispatch(self, body: Dispatch) -> dict[str, Any]:
        """锁顺序：已有本人作用域 → 原事项 → 在职身份。只接受当次批准人的明确派发。"""
        a = self.actor
        # 排除请求编号，避免两个终端为完全相同的派工生成不同编号而重复创建。
        # 包含标题、负责人、初始日期和验收标准，允许同一版本分派多项不同工作。
        intent = fingerprint(["dispatch", a.user_id, body.model_dump(mode="json", exclude={"request_key"})])
        prior = self.repo.replay(body.request_key, intent)
        if prior is not None:
            return self.detail(prior)
        require(body.confirmed, 422, "confirmation_required", "请确认将行动内容交给所选负责人")
        require_approved(self.repo.session, a, body.matter_id, body.matter_version, lock=True)
        require(
            body.assignee_id in self.repo.members(body.assignee_id),
            422,
            "invalid_assignee",
            "请选择本企业在职负责人",
        )
        self.repo.unique_dispatch(intent)
        require(body.due_date >= today(), 422, "invalid_due_date", "截止日期不能早于北京时间今天")
        row = Action(
            id=str(uuid4()),
            tenant_id=a.tenant_id,
            matter_id=body.matter_id,
            matter_version=body.matter_version,
            dispatcher_id=a.user_id,
            assignee_id=body.assignee_id,
            title=body.title,
            criteria=body.criteria,
            intent=intent,
            due_date=body.due_date,
            version=1,
            status="todo",
            progress=0,
        )
        return self.record(row, "create", "派发行动", None, body.request_key, intent)

    def update(self, identifier: str, body: ActionUpdate) -> dict[str, Any]:
        """先认响应丢失的同键重试，再锁行校验版本。两端的相反验收不能同时落库。"""
        # 没有使用新能力的请求必须沿用 0043 的指纹，避免升级后重试被误判成不同意图。
        fields = body.model_dump(mode="json")
        for key in ("assignee_id", "attachment_id"):
            if fields[key] is None:
                fields.pop(key)
        digest = fingerprint(["update", identifier, fields])
        prior = self.repo.replay(body.request_key, digest)
        if prior is not None:
            return self.detail(prior)
        row = self.repo.get(identifier, lock=True)
        require(row.version == body.version, 409, "version_conflict", "行动已更新，请刷新后重新核对")
        next_state = transition(
            row.status,
            row.progress,
            row.due_date,
            self.dispatcher(row),
            row.assignee_id == self.actor.user_id,
            body.model_dump(),
        )
        previous = None
        # 核对接手人及文件时尚未写入新版本；避免 SELECT 自动刷新半成品。
        with self.repo.session.no_autoflush:
            if body.operation == "reassign":
                target = body.assignee_id
                if not target or target == row.assignee_id or target not in self.repo.members(target):
                    raise ActionError(422, "invalid_assignee", "请选择另一位本企业在职成员")
                previous, row.assignee_id = row.assignee_id, target
            proof = None
            if body.attachment_id:
                result = bind_document(self.repo.session, self.actor, body.attachment_id)
                if not result:
                    raise ActionError(
                        422, "invalid_attachment", "请选择本人已上传、可读取且不超过 10 MiB 的文档"
                    )
                proof = ActionProof(
                    action_id=row.id,
                    tenant_id=row.tenant_id,
                    version=row.version + 1,
                    owner_id=self.actor.user_id,
                    file_id=body.attachment_id,
                    name=result.name,
                    size_bytes=len(result.content),
                    sha256=result.digest,
                )
        # 成员或附件核验失败时不改变内存中的进度、状态；事件与附件随本请求共同回滚。
        row.status, row.progress, row.due_date = next_state
        row.version += 1
        return self.record(
            row, body.operation, body.note, body.evidence, body.request_key, digest, previous, proof
        )

    def record(
        self,
        row: Action,
        operation: str,
        note: str,
        evidence: str | None,
        key: str,
        digest: str,
        previous: str | None = None,
        proof: ActionProof | None = None,
    ) -> dict[str, Any]:
        """每次流转固定当时期限与进度。验收和延期只追加事件，不改写过去的凭证。"""
        row.updated_at = datetime.now(UTC)
        self.repo.record(
            row,
            ActionEvent(
                previous_assignee_id=previous,
                new_assignee_id=row.assignee_id if previous else None,
                tenant_id=row.tenant_id,
                action_id=row.id,
                actor_id=self.actor.user_id,
                version=row.version,
                operation=operation,
                status=row.status,
                progress=row.progress,
                due_date=row.due_date,
                at=row.updated_at,
                note=note,
                evidence=evidence,
                request_key=key,
                digest=digest,
            ),
        )
        if proof is not None:
            self.repo.session.add(proof)
            self.repo.session.flush()
        return self.detail(row)
