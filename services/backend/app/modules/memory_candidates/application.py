"""受控候选用例；事务由调用方持有，所有写操作先锁本人 scope。

排队与用户消息共用事务，不收正文/客户端权属。处理、确认再次比较来源全文
摘要、版本、Consent 和设置代次；任一改变都不能把旧任务升级为新授权任务。
默认确定性提取。冲突保留 pending，确认也不覆盖已有事实，须先手工解决旧记忆。
"""

from dataclasses import dataclass, field
from typing import Any
from .domain import CandidateError, ExtractionResult, Fact
from .extraction import LocalExtractor, automatic_allowed, result_valid
from .ports import CandidateStore, WorkspaceAccess

FROZEN = ("source_version", "source_digest", "authorization", "settings_stamp", "mode")


@dataclass(frozen=True)
class ExtractionWork:
    """短事务读出的瞬时快照；不含 Session/仓储，不入任务表或日志。

    同任务可能被多个本地 worker 计算，最终只有持本人锁且版本匹配的完成者
    能落库。content=None 表示取快照时已完成 stale 转移，不应再调用提取器。
    没有收费领取租约，故本轮不得将此重跑语义用于真实模型或真实费用。
    """

    candidate_id: str
    message_id: str
    version: int
    source_version: int
    source_digest: str
    authorization: str
    settings_stamp: str
    mode: str
    content: str | None = field(repr=False)


class Candidates:
    def __init__(self, store: CandidateStore, workspace: WorkspaceAccess):
        self.store, self.workspace = store, workspace

    def enqueue(self, message_id: str) -> dict[str, Any] | None:
        snapshot = self.workspace.snapshot(message_id)
        # 会议必须走逐次明确授权入口，不能通过消息自动钩子隐式创建候选。
        if snapshot is None or snapshot.get("explicit_only"):
            return None
        old = self.store.rows(message_id=message_id, source_version=snapshot["source_version"])
        if old:
            return old[0]
        return self.store.add(message_id=message_id, **{key: snapshot[key] for key in FROZEN})

    def current(self, row: dict[str, Any]) -> dict[str, Any] | None:
        snapshot = self.workspace.snapshot(row["message_id"])
        return snapshot if snapshot and all(snapshot[key] == row[key] for key in FROZEN) else None

    def disposition(self, fact: Fact, candidate_id: str) -> str | None:
        for row in self.store.rows(fingerprint=fact.fingerprint()):
            if row["id"] != candidate_id and row["status"] in (
                "accepted",
                "rejected",
                "suppressed",
                "pending",
            ):
                return "duplicate_or_rejected"
        conflict = False
        for row in self.workspace.memories():
            data = row["data"]
            if data.get("category") == fact.category and data.get("key") == fact.field:
                if data.get("value") == fact.value:
                    return "deleted_fact" if row["status"] == "deleted" else "duplicate_memory"
                if row["status"] != "deleted":
                    conflict = True
        return "memory_conflict" if conflict else None

    def prepare_one(self) -> ExtractionWork | None:
        """先本人锁再刷新任务；只读取当前授权原文，调用方提交后才能执行策略。"""
        # snapshot 在获取任何候选更新锁之前锁本人；不可先锁候选再倒序锁工作区。
        rows = self.store.rows(status="queued", limit=1, local_only=True)
        if not rows:
            return None
        row = rows[0]
        snapshot = self.current(row)
        # 取锁前的读取可能陈旧；本人锁取得后再读任务状态，已完成的任务不再计算。
        row = self.store.get(row["id"])
        # 取锁前模型确认可能已建立独立意图；取得本人锁后再次核对本地队列归属。
        # 否则旧读取会把模型候选的新版本当成本地工作，抢先改变收费任务的宿主。
        if row["status"] != "queued" or not self.store.rows(id=row["id"], local_only=True, limit=1):
            return None
        if snapshot is None:
            self.store.change(row["id"], status="stale", fact=None, reason="source_or_authorization_changed")
        return ExtractionWork(
            candidate_id=row["id"],
            message_id=row["message_id"],
            version=row["version"],
            content=snapshot["content"] if snapshot else None,
            **{key: row[key] for key in FROZEN},
        )

    def complete_one(self, work: ExtractionWork, result: ExtractionResult) -> bool:
        """独立完成事务：重验来源、授权、设置、任务版本和证据，再原子写入。

        策略执行中来源编辑/删除、撤回或设置变更都使旧结果失效。并发重复完成
        返回 False；故障回滚仍 queued，本地或合成策略可安全重跑。绝不调用模型。
        """
        row = self.store.get(work.candidate_id)
        snapshot = self.current(row)
        row = self.store.get(work.candidate_id)
        if row["status"] != "queued" or row["version"] != work.version:
            return False
        if snapshot is None:
            self.store.change(row["id"], status="stale", fact=None, reason="source_or_authorization_changed")
            return True
        if (
            row["message_id"] != work.message_id
            or any(row[key] != getattr(work, key) for key in FROZEN)
            or snapshot["content"] != work.content
        ):
            raise CandidateError(409, "extraction_work_mismatch", "提取快照不匹配，请重新读取任务")
        fact = result.fact
        if not result_valid(snapshot["content"], result) or fact is None:
            # 不将可注入结果中的任意 reason 写入数据库，避免回显正文或超长错误。
            reasons = {
                "unsupported_local_statement",
                "model_input_out_of_bounds",
                "model_schema_invalid",
                "model_no_eligible_fact",
                "model_evidence_invalid",
            }
            unsupported_reason = (
                result.reason if fact is None and result.reason in reasons else "extraction_evidence_invalid"
            )
            self.store.change(row["id"], status="unsupported", fact=None, reason=unsupported_reason)
            return True
        reason = self.disposition(fact, row["id"])
        values: dict[str, Any] = {"fingerprint": fact.fingerprint(), "reason": reason}
        if reason and reason != "memory_conflict":
            values.update(status="suppressed", fact=None)
        elif row["mode"] == "automatic" and reason is None and automatic_allowed(result):
            values.update(
                status="accepted",
                fact=None,
                memory_id=self.workspace.save(
                    fact.data(), row["message_id"], row["source_version"], row["source_digest"]
                ),
            )
        else:
            review_reason = (
                "model_review_required" if result.kind == "model" else "natural_language_review_required"
            )
            values.update(
                status="pending",
                fact=fact.data(),
                reason=reason or (None if automatic_allowed(result) else review_reason),
            )
        self.store.change(row["id"], **values)
        return True

    def process_one(self) -> bool:
        """兼容旧模块调用的纯本地短路径；不允许注入策略，保证锁中不会调用外部端口。

        正式 worker 使用 prepare/complete 两个独立事务。本方法只运行固定的、
        无 IO 的 LocalExtractor，供既有单事务本地使用与回归，不能装配模型。
        """
        work = self.prepare_one()
        if work is None:
            return False
        if work.content is None:
            return True
        return self.complete_one(work, LocalExtractor()(work.content))

    def read(self, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        if page < 1 or not 1 <= page_size <= 100:
            raise CandidateError(422, "invalid_page", "分页范围无效")
        rows = self.store.rows(limit=page_size, offset=(page - 1) * page_size)
        result = []
        for row in rows:
            # 不外泄内部摘要/授权戳；来源失效 pending 正文不得再展示或确认。
            valid = self.current(row) is not None if row["status"] == "pending" else False
            result.append(
                {
                    "id": row["id"],
                    "version": row["version"],
                    "status": "stale" if row["status"] == "pending" and not valid else row["status"],
                    "fact": row["fact"] if valid else None,
                    "memory_id": row["memory_id"],
                    "reason": row["reason"] if valid else None,
                }
            )
        return {"items": result, "total": self.store.count(), "page": page, "page_size": page_size}

    def decide(self, resource_id: str, version: int, confirm: bool) -> dict[str, Any]:
        row = self.store.get(resource_id)
        snapshot = self.current(row)  # 本人锁 -> 候选刷新 -> 乐观版本检查。
        row = self.store.get(resource_id)
        if row["version"] != version:
            raise CandidateError(409, "version_conflict", "候选已更新，请刷新")
        if snapshot is None:
            raise CandidateError(409, "candidate_stale", "来源或授权已变化，请勿确认旧候选")
        if row["status"] != "pending" or not row["fact"]:
            raise CandidateError(409, "invalid_transition", "当前候选不可处理")
        if confirm:
            try:
                fact = Fact(**row["fact"])
            except TypeError:
                # 历史 JSON、人工修复或持久化污染不能变成 500/绕过证据校验。
                # 只转换 DTO 解码错误；来源/仓储故障仍沿原调用链传播并回滚。
                raise CandidateError(
                    409, "candidate_evidence_invalid", "候选结构无效，请拒绝并重新核对"
                ) from None
            # 确认也不盲信持久化 JSON；拒绝不依赖正文可解析，仍可清除有问题的候选。
            kind = "model" if fact.extractor_version == "model-evidence-v1" else "local"
            if not result_valid(snapshot["content"], ExtractionResult(fact, kind)):
                raise CandidateError(409, "candidate_evidence_invalid", "候选证据不匹配，请拒绝并重新核对")
            reason = self.disposition(fact, resource_id)
            if reason:
                raise CandidateError(409, reason, "存在重复、已删除或冲突记忆，请先核对现有记忆")
            memory_id = self.workspace.save(
                fact.data(), row["message_id"], row["source_version"], row["source_digest"]
            )
            updated = self.store.change(resource_id, status="accepted", memory_id=memory_id, fact=None)
        else:
            updated = self.store.change(resource_id, status="rejected", fact=None, reason="user_rejected")
        return {key: updated[key] for key in ("id", "version", "status", "memory_id")}
