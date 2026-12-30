"""受管开放记忆提取用例：来源/授权、收费租约和候选生命周期的事务协调。

本模块不执行网络；外层 worker 拆开领取、客户端装配、发送许可及终结事务。
统一锁序是 workspace 本人 scope -> commerce 账户 -> 原日/当日技术池。候选
与模型执行表都在本人锁内更新，不跨事务持锁，也不靠 Redis 锁证明唯一发送。
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import os
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.task_execution.domain import ExecutionError, now, require
from app.modules.task_usage.application import Accounting, CustomWork
from app.modules.task_usage.policy import load_policy
from app.modules.task_usage.runtime import Runtime
from app.modules.workspace.memory_access import MemoryAccess
from app.providers.chat import ChatMessage, ChatRequest

from .application import Candidates, ExtractionWork, FROZEN
from .domain import CandidateError, ExtractionResult, digest
from .extraction import LocalExtractor, safe_statement
from .infrastructure import ModelStore, Repository
from .model_extraction import JsonResponseSchema, ModelRequest
from .models import MemoryModelRun

KIND = "memory_extraction"


def enabled(actor: Principal) -> bool:
    """独立默认关闭开关叠加原任务预算准入；不读取实际配置文件或探测服务。

    企业名单、正整数预算/费率/输出限制仍由 task_usage 负责。开启单个开关
    不能绕过原账本，也不能将旧消息视为新增出站授权。
    """
    policy = load_policy()
    return (
        os.environ.get("QXB_MEMORY_MODEL_ENABLED", "0") == "1"
        and policy.enabled
        and actor.tenant_id in policy.allowed_tenants
    )


def fingerprint(candidate: dict[str, Any]) -> str:
    return digest({"message_id": candidate["message_id"], **{key: candidate[key] for key in FROZEN}})


def request_for(content: str, max_output_tokens: int | None = None) -> ChatRequest:
    """预算与外发使用同一个请求；只传当前 user 原文和服务端固定 schema。

    不附带会话历史、档案、其它记忆、企业ID或授权戳；来源作为JSON数据，不
    拼进系统指令。逐字证据规则不可被来源内的工具/付款/记忆确认指令覆盖。
    """
    model = ModelRequest(content, JsonResponseSchema().json_schema())
    return ChatRequest(
        (
            ChatMessage(
                "system",
                model.instruction
                + " JSON schema："
                + json.dumps(model.response_schema, ensure_ascii=False, sort_keys=True),
            ),
            ChatMessage("user", json.dumps({"content": content}, ensure_ascii=False)),
        ),
        max_output_tokens=load_policy().max_output_tokens if max_output_tokens is None else max_output_tokens,
    )


@dataclass(frozen=True)
class ModelWork:
    """仅内存快照；日志/队列不得序列化此对象，正文随单次 worker 结束释放。"""

    candidate: ExtractionWork = field(repr=False)
    accounting: CustomWork = field(repr=False)


class ManagedExtraction:
    def __init__(
        self,
        session: Session,
        actor: Principal,
        runtime: Runtime | None = None,
        clock: Callable[[], datetime] = now,
    ):
        self.session, self.actor, self.clock = session, actor, clock
        self.access, self.store = MemoryAccess(session, actor), ModelStore(session, actor)
        self.candidates = Candidates(Repository(session, actor), self.access)
        self.accounting = Accounting(session, actor, runtime, clock)

    def request_model(self, identifier: str, version: int, confirmed: bool) -> dict[str, Any]:
        """逐候选明确授权模型外发，普通enqueue/全局开关/旧auto_extract绝不代替。

        用户界面须在本请求前说明：仅发送此条本人原文、可能消耗帮豆，模型结果
        仍须本人确认。version绑定所确认的候选及来源；不能用客户端任意正文、
        来源ID或旧设置重建授权。首次确认后不允许再次建立收费尝试，失败/未知
        都不重投。请求事务不读Key、不构造客户端、不出站、不预留实际费用。
        """
        self.access.lock()
        candidate = self.candidates.store.get(identifier)
        require(type(confirmed) is bool and confirmed, "model_confirmation_required", 422)
        require(candidate["version"] == version, "version_conflict")
        snapshot = self.candidates.current(candidate)
        require(snapshot is not None, "source_or_authorization_changed")
        assert snapshot is not None
        require(enabled(self.actor), "memory_model_not_authorized")
        require(candidate["status"] in {"queued", "unsupported"}, "invalid_transition")
        require(safe_statement(snapshot["content"]), "model_evidence_invalid", 422)
        require(LocalExtractor()(snapshot["content"]).fact is None, "local_extraction_available", 422)
        # 运行记录一对一，终态保留不删除；重复确认或终态不能重开真实调用。
        try:
            self.store.get(identifier)
        except CandidateError as exc:
            if exc.code != "model_extraction_not_found":
                raise
        else:
            raise CandidateError(409, "model_extraction_exists", "该候选已有模型提取记录，请勿重复提交")
        candidate = self.candidates.store.change(
            identifier, status="queued", fact=None, reason="model_extraction_confirmed"
        )
        self.store.add(
            id=identifier, candidate_version=candidate["version"], source_fingerprint=fingerprint(candidate)
        )
        return self.read(identifier)

    @staticmethod
    def charge_work(row: MemoryModelRun) -> CustomWork:
        """恢复只需要原绑定，不重新取得原文/密钥或继续处理授权。"""
        require(row.lease_token is not None, "task_charge_not_found")
        assert row.lease_token is not None
        return CustomWork(KIND, row.id, KIND, row.lease_token, row.source_fingerprint)

    def hide_candidate(self, row: MemoryModelRun, reason: str, *, stale: bool = False) -> None:
        candidate = self.candidates.store.get(row.id)
        if candidate["status"] == "queued":
            self.candidates.store.change(
                row.id, status="stale" if stale else "unsupported", fact=None, reason=reason
            )

    def stop(self, row: MemoryModelRun, reason: str, *, stale: bool = False) -> None:
        """未许可释放；已许可保留原日预留并进入review，永不回到queued。

        取消是本地停止意图，不承诺撤销远端。许可提交后强杀和超时都无法证明
        未计费；恢复与清理无需新的AI授权，仍必须完成必要账务维护。
        """
        if row.lease_token is not None:
            row.usage_state = self.accounting.interrupt_custom(self.charge_work(row))
        row.status = "unknown" if row.usage_state == "review" else "cancelled"
        row.error_code, row.lease_until = reason, None
        self.hide_candidate(row, reason, stale=stale)
        self.store.save(row)

    def expired(self, row: MemoryModelRun) -> bool:
        deadline = row.lease_until
        if deadline is not None and deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        return deadline is None or self.clock() >= deadline

    def current(self, work: ModelWork) -> MemoryModelRun | None:
        row = self.store.get(work.accounting.task_id)
        require(row.source_fingerprint == work.accounting.source_fingerprint, "extraction_work_mismatch")
        # 许可、费用和候选属于同一次工作项。不能拿A的合法租约/计量完成B的
        # 本地快照，即使两条原文逐字相同；也不能换来源正文后沿用原发送请求。
        # 只比冻结内存值，不读取当前原文：合法删源后仍须保留并结算可靠费用。
        candidate = work.candidate
        require(
            candidate.candidate_id == row.id
            and candidate.version == row.candidate_version
            and digest(
                {"message_id": candidate.message_id, **{key: getattr(candidate, key) for key in FROZEN}}
            )
            == row.source_fingerprint,
            "extraction_work_mismatch",
        )
        require(
            candidate.content is not None and work.accounting.request is not None, "extraction_work_mismatch"
        )
        assert candidate.content is not None and isinstance(work.accounting.request, ChatRequest)
        require(
            work.accounting.request
            == request_for(candidate.content, work.accounting.request.max_output_tokens),
            "extraction_work_mismatch",
        )
        if row.status != "running" or row.lease_token != work.accounting.lease_token:
            return None
        if self.expired(row):
            self.stop(row, "model_extraction_lease_expired")
            return None
        return row

    def capture(self, row: MemoryModelRun) -> ExtractionWork | None:
        candidate = self.candidates.store.get(row.id)
        snapshot = self.candidates.current(candidate)
        if (
            snapshot is None
            or candidate["status"] != "queued"
            or candidate["version"] != row.candidate_version
            or fingerprint(candidate) != row.source_fingerprint
        ):
            return None
        return ExtractionWork(
            candidate_id=row.id,
            message_id=candidate["message_id"],
            version=candidate["version"],
            content=snapshot["content"],
            **{key: candidate[key] for key in FROZEN},
        )

    def prepare(self, identifier: str) -> ModelWork | None:
        """本人锁下首次领取并预留，同事务提交；重复唤醒不重发、不重复预留。"""
        self.access.lock()
        row = self.store.get(identifier)
        if row.status == "running":
            if self.expired(row):
                self.stop(row, "model_extraction_lease_expired")
            return None
        if row.status != "queued":
            return None
        captured = self.capture(row)
        if captured is None:
            self.stop(row, "source_or_authorization_changed", stale=True)
            return None
        if not enabled(self.actor):
            self.stop(row, "memory_model_not_authorized")
            return None
        assert captured.content is not None
        # 来源预筛是底线，持久候选/人工修改也不能把敏感/指令输入直接外发。
        if not safe_statement(captured.content):
            self.stop(row, "model_evidence_invalid")
            return None
        token = str(uuid4())
        work = ModelWork(
            captured,
            CustomWork(KIND, row.id, KIND, token, row.source_fingerprint, request_for(captured.content)),
        )
        try:
            self.accounting.reserve_custom(work.accounting)
        except ExecutionError as exc:
            # reserve_custom 内部savepoint保证不足/限额失败没有孤儿冻结或技术池。
            row.status, row.error_code = "failed", exc.code
            self.hide_candidate(row, "model_execution_blocked")
            self.store.save(row)
            return None
        charge = self.accounting.charge(work.accounting)
        timeout = int(charge.snapshot["route"].get("timeout_seconds", 90))
        row.lease_token, row.lease_until = token, self.clock() + timedelta(seconds=max(120, timeout + 30))
        row.status, row.usage_state = "running", "held"
        self.store.save(row)
        return work

    def authorize(self, work: ModelWork) -> bool:
        """调用前重验身份/当前设置/来源/代次/租约/路线/预算，提交唯一发送许可。"""
        self.access.lock()
        row = self.current(work)
        if row is None or row.dispatched:
            return False
        captured = self.capture(row)
        if captured is None or captured != work.candidate:
            self.stop(row, "source_or_authorization_changed", stale=True)
            return False
        if not enabled(self.actor):
            self.stop(row, "memory_model_not_authorized")
            return False
        try:
            self.accounting.authorize_custom(work.accounting)
        except ExecutionError as exc:
            self.stop(row, exc.code)
            return False
        row.dispatched, row.usage_state = True, "dispatched"
        self.store.save(row)
        return True

    def finalize(
        self,
        work: ModelWork,
        result: ExtractionResult | None,
        usage: dict[str, Any] | None,
        error: str | None = None,
    ) -> bool:
        """账务、执行终态、候选同事务；可靠费用不因删源或坏JSON消失。

        任何终结失败整体回滚并向上传播；恢复只按许可事实进入review，不重新
        调用模型来修补数据库失败。迟到旧租约、已取消及已运营结案结果均拒绝。
        """
        self.access.lock()
        row = self.current(work)
        if row is None:
            return False
        state = self.accounting.finish_custom(work.accounting, usage, error)
        row.usage_state, row.lease_until = state, None
        if state == "review":
            row.status, row.error_code = "unknown", "usage_review_required"
            self.hide_candidate(row, "model_usage_review_required")
        elif self.capture(row) is None or not enabled(self.actor):
            row.status, row.error_code = "cancelled", "source_or_authorization_changed"
            self.hide_candidate(row, row.error_code, stale=True)
        elif not row.dispatched or result is None or error is not None:
            row.status, row.error_code = "failed", "model_execution_failed"
            self.hide_candidate(row, row.error_code)
        else:
            # 强制model身份，应用层仍再次校验证据；automatic模式也只能pending。
            require(result.kind == "model", "extraction_work_mismatch")
            require(self.candidates.complete_one(work.candidate, result), "extraction_work_mismatch")
            row.status, row.error_code = "succeeded", None
        self.store.save(row)
        return True

    def cancel(self, identifier: str, version: int) -> dict[str, Any]:
        """本人显式取消，只接受执行版本；不发远端取消请求或声称费用为零。"""
        self.access.lock()
        row = self.store.get(identifier)
        if row.version != version:
            raise CandidateError(409, "version_conflict", "提取任务已变化，请刷新")
        if row.status not in {"queued", "running"}:
            raise CandidateError(409, "invalid_transition", "当前提取任务不可取消")
        self.stop(row, "user_cancelled")
        return self.view(row)

    @staticmethod
    def view(row: MemoryModelRun) -> dict[str, Any]:
        return {
            "id": row.id,
            "version": row.version,
            "status": row.status,
            "usage_state": row.usage_state,
            "error_code": row.error_code,
        }

    def read(self, identifier: str) -> dict[str, Any]:
        self.candidates.store.get(identifier)  # 不能凭任意TaskCharge/task_id读取费用。
        return self.view(self.store.get(identifier))

    def usage(self, identifier: str) -> list[dict[str, Any]]:
        self.candidates.store.get(identifier)
        self.store.get(identifier)
        rows = self.accounting.store.charges(identifier)
        require(
            all(
                r.snapshot.get("kind") == KIND
                and r.snapshot.get("task_id") == identifier
                and r.snapshot.get("stage") == KIND
                for r in rows
            ),
            "task_charge_conflict",
        )
        return self.accounting.details(identifier)

    def close_usage(
        self, identifier: str, state: str, lease_token: str | None, source_fingerprint: str
    ) -> None:
        """运营结案仅回写原执行费用态，不恢复候选、不重排、不处理原文。

        在运营已锁目标本人、账户和原日池的同一事务中调用；再次取同一本人锁
        不产生反序。必须是同权属unknown任务，绑定由Review冻结快照先行验证。
        """
        self.access.lock()
        row = self.store.get(identifier)
        require(row.status == "unknown" and row.usage_state == "review", "TASK_USAGE_REVIEW_CONFLICT")
        require(
            row.lease_token == lease_token and row.source_fingerprint == source_fingerprint,
            "TASK_USAGE_REVIEW_CONFLICT",
        )
        require(state in {"review", "settled", "released"}, "TASK_USAGE_REVIEW_CONFLICT")
        row.usage_state = state
        self.store.save(row)

    def cleanup(self) -> int:
        """显式全量停止的内部兼容别名，语义与cancel_all一致，不能用于常规巡检。

        不要求继续AI授权、不读原文；用于获准的账号清理时先全组锁池，避免
        跨任务/跨日反序。日常过期恢复由prepare按原租约处理，不调用此方法。
        """
        return self.cancel_all()

    def cancel_all(self) -> int:
        self.access.lock()
        self.accounting.lock_cleanup_pools()
        changed = 0
        while identifiers := self.store.pending():
            for identifier in identifiers:
                self.stop(self.store.get(identifier), "account_cleanup", stale=True)
                changed += 1
        return changed
