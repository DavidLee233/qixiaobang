"""问答执行数据适配：短事务准入、领取、终结与用量事实。

固定锁顺序：所有者workspace作用域→企业档案作用域→企业知识库作用域（使用资料时）→平台日额度→chat/commerce。
不在此模块发网络请求。queued行是事务outbox，队列只作唤醒；running进程
中断后按模型是否获准发送分别释放或标unknown，均不重投。所有用户数据SQL同时带企业/所有者，平台日额度
仅在受信内部上下文访问，Key只在领取成功后交给内存工作项，不进入持久表。
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from typing import Any
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from app.identity import processing_identity_active
from app.modules.commerce.public import DecisionFiles, UsageBudget
from app.modules.commerce.domain import CommerceError
from app.modules.model_admin.public import chat_key, default_chat_snapshot, platform_scope
from app.modules.model_admin.vault import VaultUnavailable
from app.modules.workspace.domain import WorkspaceError
from app.modules.task_execution.domain import ExecutionError
from app.modules.workspace.public import ChatAccess
from app.providers.chat import ChatMessage, ChatRequest, ChatResult
from app.providers.common import ObjectRef
from app.providers.media import ProviderJob
from .infrastructure import Repository
from .models import ChatExecution, ChatQuota, ChatRun, ChatSourceQuota, now
from .policy import load_policy, points_for
from .skill_access import current_skill, resolve_prompt
from app.modules.capability_admin.public import CapabilityError
from .evidence import Evidence, checked_answer, with_evidence
from .source_config import source_config
from .supplemental import POLL_LIMIT, POLL_SECONDS, SUPPLEMENT_BYTES, SourceFailure, initial_status


# 首次发送和失联接管共用同一时长。片段可续更新任务时间，但不能延长尚未
# 发起的首次请求许可；许可事务本身的提交等待也占用这段时间。
WORKER_TIMEOUT = timedelta(seconds=120)


def digest_context(messages: list[dict[str, str]]) -> str:
    """仅持久化上下文摘要作变更检测，不复制可能敏感的历史消息正文。"""
    return hashlib.sha256(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Work:
    run_id: str
    version: int
    quota_day: str
    snapshot: dict[str, Any] = field(repr=False)
    api_key: str = field(repr=False)
    request: ChatRequest = field(repr=False)
    document: ObjectRef | None = None
    document_data: bytes | None = field(default=None, repr=False)


class ExecutionRepository:
    def __init__(self, session: Session, actor: Principal):
        self.s, self.actor = session, actor
        self.runs, self.access = Repository(session, actor), ChatAccess(session, actor)
        self.budget = UsageBudget(session, actor)
        self.evidence = Evidence(session, actor)
        self.files = DecisionFiles(session, actor)
        # 仅本次许可事务向执行器交付的绝对截止时间；提交失败时调用方不得使用。
        self.dispatch_deadline: datetime | None = None

    def quota(self, day: str) -> ChatQuota:
        """调用者必须处于platform_scope；幂等创建后行锁保证多worker/企业共享上限。"""
        if self.s.get_bind().dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            insert: Any = pg_insert
        else:
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            insert = sqlite_insert
        self.s.execute(
            insert(ChatQuota)
            .values(day=day, reserved_tokens=0, used_tokens=0, review_count=0)
            .on_conflict_do_nothing()
        )
        # 平台日池由不同企业共享；等待行锁期间别的事务可能已增减预留或待核对数。
        # 必须基于锁定后的行回算，不能用当前 Session 曾读到的数值覆盖其他任务。
        return self.s.scalars(
            select(ChatQuota)
            .where(ChatQuota.day == day)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()

    def execution(self, run_id: str) -> ChatExecution | None:
        return self.s.scalar(
            select(ChatExecution)
            .execution_options(populate_existing=True)
            .where(
                ChatExecution.run_id == run_id,
                ChatExecution.tenant_id == self.actor.tenant_id,
                ChatExecution.owner_id == self.actor.user_id,
            )
        )

    def admit(
        self,
        row: dict[str, Any],
        use_knowledge: bool,
        skill_id: str,
        sources: dict[str, Any] | None = None,
        use_company_profile: bool = False,
        use_memories: bool = False,
        stream: bool = False,
        semantic_memories: bool = False,
    ) -> dict[str, Any]:
        policy = load_policy()
        if semantic_memories and (
            not use_memories or os.environ.get("QXB_MEMORY_SEMANTIC_ENABLED", "0") != "1"
        ):
            return self.runs.transition(row["id"], "blocked", "semantic_disabled")
        if not policy.enabled:
            return row
        if self.actor.tenant_id not in policy.allowed_tenants:
            return self.runs.transition(row["id"], "blocked", "chat_not_authorized")
        if stream and os.environ.get("QXB_CHAT_STREAMING_ENABLED", "0") != "1":
            return self.runs.transition(row["id"], "blocked", "streaming_unavailable")
        route = source_config(self.actor.tenant_id, self.s) if sources else None
        if sources and route and not route.supports(sources):
            return self.runs.transition(row["id"], "blocked", "external_sources_unavailable")
        file_id = sources.get("document_id") if sources else None
        document = self.files.reference(file_id) if file_id else None
        if file_id and document is None:
            return self.runs.transition(row["id"], "blocked", "document_unavailable")
        snapshot = default_chat_snapshot(self.s)
        if snapshot is None:
            return self.runs.transition(row["id"], "blocked", "model_not_ready")
        busy = self.s.scalar(
            self.runs.scoped()
            .where(
                ChatRun.conversation_id == row["conversation_id"],
                ChatRun.status.in_(["queued", "running", "stopping"]),
            )
            .limit(1)
        )
        if busy is not None:
            return self.runs.transition(row["id"], "blocked", "conversation_busy")
        try:
            messages = self.access.chat_context(
                row["conversation_id"], row["message_id"], policy.max_input_bytes
            )
        except WorkspaceError:
            return self.runs.transition(row["id"], "blocked", "chat_input_too_large")
        try:
            prompt_version, prompt, capability_skill = resolve_prompt(
                self.s,
                self.actor,
                skill_id,
                external=bool(sources),
                context=use_company_profile or use_memories,
            )
        except CapabilityError:
            return self.runs.transition(row["id"], "blocked", "skill_unavailable")
        if capability_skill is not None:
            snapshot["capability_skill"] = capability_skill
        refs, excerpts = self.evidence.prepare(
            messages[-1]["content"],
            use_knowledge=use_knowledge,
            use_company_profile=use_company_profile,
            use_memories=use_memories and not semantic_memories,
        )
        # 外部采集即使未选本地知识，也会把问题包入 JSON。按最终结构预留，
        # 防止引号、反斜杠等转义把原问题的字节数扩大后突破预留。
        outbound = with_evidence(messages, excerpts or ("[]" if sources else ""))
        # UTF-8字节加固定协议余量是保守工程预留，不是厂商tokenizer。真实用量越界
        # 时保留待核对并阻断本任务结算，绝不截断用量或伪造零成本。
        reserve = (
            sum(len(x["content"].encode()) + 32 for x in outbound)
            + len(prompt.encode())
            + 512
            + policy.max_output_tokens
            + (SUPPLEMENT_BYTES + 80 if sources else 0)
            + (20000 if semantic_memories else 0)
        )
        points = points_for(reserve, policy.tokens_per_point)
        day = now().date().isoformat()
        with platform_scope(self.s):
            quota = self.quota(day)
            if (
                quota.review_count
                or quota.reserved_tokens + quota.used_tokens + reserve > policy.daily_tokens
            ):
                return self.runs.transition(row["id"], "blocked", "daily_budget_exhausted")
            # 积分不足不留下孤儿预留/额度；savepoint失败后仍可提交明确的blocked任务。
            try:
                with self.s.begin_nested():
                    budget_id = self.budget.reserve(row["id"], points)
            except CommerceError:
                return self.runs.transition(row["id"], "blocked", "insufficient_points")
            quota.reserved_tokens += reserve
            self.s.flush()
        snapshot.update(
            {
                "prompt_version": prompt_version,
                "skill_id": skill_id,
                "use_knowledge": use_knowledge,
                "use_company_profile": use_company_profile,
                "use_memories": use_memories,
                "evidence": refs,
                "context_digest": digest_context(messages),
                "processing_stamp": self.access.processing_stamp(),
                "max_input_bytes": policy.max_input_bytes,
                "max_output_tokens": policy.max_output_tokens,
                "tokens_per_point": policy.tokens_per_point,
                "pricing_version": policy.version,
                "reserved_points": points,
                "stream": stream,
                "semantic_memories": semantic_memories,
            }
        )
        if sources and route:
            snapshot.update(
                sources=sources,
                source_routes=route.stamp(sources),
                source_status=initial_status(sources),
                document_size=document.size_bytes if document else None,
            )
        self.s.add(
            ChatExecution(
                run_id=row["id"],
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
                snapshot=snapshot,
                budget_id=budget_id,
                quota_day=day,
                reserved_tokens=reserve,
            )
        )
        self.s.flush()
        return self.visible(self.runs.transition(row["id"], "queued", None))

    def cancel(self, row: dict[str, Any]) -> None:
        item = self.execution(row["id"])
        if item is None or item.usage_state != "held":
            return
        # 仅供未领取queued取消及发送前预检失败使用；running外发后不能调用本方法。
        with platform_scope(self.s):
            quota = self.quota(item.quota_day)
            quota.reserved_tokens -= item.reserved_tokens
            self.s.flush()
        self.budget.finish(row["id"], item.budget_id, 0)
        item.usage_state, item.settled_points = "released", 0
        self.clear_source_intent(item)
        self.s.flush()

    def claim(self) -> Work | None:
        """调用方先设置本人RLS，领取事务提交成功后才允许构造网络客户端。"""
        self.access.store.lock()
        # 已取得模型发送许可的崩溃/强杀只能认定结果未知，保留额度且不重投。
        # 本轮资料任务许可前中断能确认模型未调用，下面单独释放模型预留。
        recovered = False
        for run in self.s.scalars(self.runs.scoped().where(ChatRun.status.in_(["running", "stopping"]))):
            updated = (
                run.updated_at.replace(tzinfo=timezone.utc)
                if run.updated_at.tzinfo is None
                else run.updated_at
            )
            if updated < now() - WORKER_TIMEOUT:
                item = self.execution(run.id)
                if (
                    item
                    and (
                        item.snapshot.get("sources")
                        or item.snapshot.get("use_company_profile")
                        or item.snapshot.get("use_memories")
                        or item.snapshot.get("stream")
                        or item.snapshot.get("capability_skill")
                    )
                    and not item.snapshot.get("model_dispatched")
                ):
                    # 模型未取得发送权，释放模型预留且不冻结其他模型任务。
                    # 如选择过外部资料，其供应商费用仍另核对，不自动补发。
                    self.cancel(self.runs.view(run))
                    self.runs.transition(
                        run.id,
                        "failed",
                        "external_sources_interrupted"
                        if item.snapshot.get("sources")
                        else "execution_interrupted_before_send",
                    )
                    recovered = True
                    continue
                if item:
                    item.usage_state = "review"
                    self.clear_source_intent(item)
                    with platform_scope(self.s):
                        quota = self.quota(item.quota_day)
                        quota.review_count += 1
                        self.s.flush()
                self.runs.transition(run.id, "unknown", "worker_interrupted_usage_unknown")
                recovered = True
        if recovered:
            # 此事务已经持日额度锁，下一轮才可按正确顺序获取资料锁。
            return None
        run = self.s.scalar(
            self.runs.scoped()
            .outerjoin(
                ChatExecution,
                (ChatExecution.run_id == ChatRun.id)
                & (ChatExecution.owner_id == ChatRun.owner_id)
                & (ChatExecution.tenant_id == ChatRun.tenant_id),
            )
            .where(ChatRun.status == "queued")
            .where(
                ChatExecution.snapshot["poll_after"].as_string().is_(None)
                | (ChatExecution.snapshot["poll_after"].as_string() <= now().isoformat())
            )
            .order_by(ChatRun.created_at, ChatRun.id)
            .limit(1)
        )
        if run is None:
            return None
        row, item = self.runs.view(run), self.execution(run.id)
        if item is None:
            self.runs.transition(run.id, "blocked", "execution_record_missing")
            return None
        # 跨 UTC 日的未发送任务不能沿用昨天额度，也不自动挪入今天挤占其他任务。
        # 这一分支没有领取、解密或外发；只释放原日的额度与对应帮豆预留。
        if item.quota_day != now().date().isoformat():
            self.cancel(row)
            self.runs.transition(run.id, "cancelled", "quota_day_rolled_over")
            return None
        document: ObjectRef | None = None
        document_data: bytes | None = None
        try:
            self.access.writable()
            self.access.check(run.conversation_id)
            policy = load_policy()
            if (
                not processing_identity_active(self.s, self.actor)
                or not policy.enabled
                or self.actor.tenant_id not in policy.allowed_tenants
            ):
                raise VaultUnavailable
            created = (
                run.created_at.replace(tzinfo=timezone.utc)
                if run.created_at.tzinfo is None
                else run.created_at
            )
            if created < now() - timedelta(minutes=5):
                raise VaultUnavailable
            snapshot: dict[str, Any] = dict(item.snapshot)
            if snapshot.get("processing_stamp") != self.access.processing_stamp():
                raise VaultUnavailable
            messages = self.access.chat_context(
                run.conversation_id, run.message_id, int(snapshot["max_input_bytes"])
            )
            if not current_skill(self.s, self.actor, snapshot):
                raise VaultUnavailable
            intent = snapshot.get("sources")
            config = source_config(self.actor.tenant_id, self.s) if intent else None
            if intent and config:
                if not config.supports(intent) or config.stamp(intent) != snapshot.get("source_routes"):
                    raise VaultUnavailable
                if file_id := intent.get("document_id"):
                    document = self.files.reference(file_id)
                    if document is None or document.size_bytes != snapshot.get("document_size"):
                        raise VaultUnavailable
                    if int(snapshot.get("poll_count", 0)) >= POLL_LIMIT:
                        self.source_timeout(run.id, row, item)
                        return None
            prompt_version, prompt, _ = resolve_prompt(
                self.s,
                self.actor,
                snapshot["skill_id"],
                external=bool(intent),
                context=bool(snapshot.get("use_company_profile") or snapshot.get("use_memories")),
            )
            if snapshot["prompt_version"] != prompt_version or snapshot["context_digest"] != digest_context(
                messages
            ):
                raise VaultUnavailable
            refs, excerpts = self.evidence.prepare(
                messages[-1]["content"],
                use_knowledge=bool(snapshot.get("use_knowledge")),
                use_company_profile=bool(snapshot.get("use_company_profile")),
                use_memories=bool(snapshot.get("use_memories")) and not snapshot.get("semantic_memories"),
                memory_rows=self.semantic_rows(run.id, messages[-1]["content"], snapshot),
            )
            if refs != snapshot.get("evidence"):
                raise VaultUnavailable
            # 准入之后另一项任务可能进入用量待核对。旧排队任务也必须停止外发，
            # 不能仅在新任务准入时检查；当前额度行在同一短事务持锁到领取提交。
            with platform_scope(self.s):
                if self.quota(item.quota_day).review_count:
                    raise VaultUnavailable
            key = chat_key(self.s, snapshot)
            if document and not snapshot.get("document_job"):
                document_data = self.files.read(document)
            if intent and config and not snapshot.get("source_slot"):
                # 模型日额度行锁已串行化同一天。只有首次领取占一个名额，轮询
                # 不叠加；失败或取消不退回，避免借失败循环突破出站上限。
                with platform_scope(self.s):
                    counter = self.s.get(ChatSourceQuota, item.quota_day)
                    if counter is None:
                        counter = ChatSourceQuota(day=item.quota_day, started_runs=0)
                        self.s.add(counter)
                    if counter.started_runs >= config.run_limit(intent):
                        raise SourceFailure("external_sources_budget_exhausted", snapshot["source_status"])
                    counter.started_runs += 1
                    self.s.flush()
                snapshot["source_slot"] = True
                item.snapshot = snapshot
        except SourceFailure as exc:
            self.cancel(row)
            self.runs.transition(run.id, "blocked", exc.code)
            return None
        except (WorkspaceError, VaultUnavailable, CommerceError, CapabilityError, ExecutionError):
            self.cancel(row)
            self.runs.transition(
                run.id,
                "cancelled",
                "external_sources_preflight_failed"
                if item.snapshot.get("source_status")
                else "execution_preflight_failed",
            )
            return None
        running = self.runs.transition(run.id, "running", None)
        # 事件版本会随流式快照递增；领取代次保持不变，仅用于判定同一执行者。
        snapshot = {**snapshot, "lease_version": running["version"]}
        item.snapshot = snapshot
        self.s.flush()
        request = ChatRequest(
            tuple(
                [ChatMessage("system", prompt)]
                + [ChatMessage(x["role"], x["content"]) for x in with_evidence(messages, excerpts)]
            ),
            int(snapshot["max_output_tokens"]),
        )
        return Work(
            run.id, running["version"], item.quota_day, snapshot, key, request, document, document_data
        )

    def semantic_rows(self, run_id: str, query: str, snapshot: dict[str, Any]) -> list[dict[str, Any]] | None:
        if not snapshot.get("semantic_completed"):
            return None
        from app.modules.semantic_memory.public import saved_results

        return saved_results(self.s, self.actor, run_id, query[:2000])

    def apply_semantic(self, work: Work, rows: list[dict[str, Any]]) -> Work | None:
        """远端召回后在短事务重新授权并装配摘录，不扩大原冻结模型预算。

        初始准入不运行语义服务，额外输入预算已预留；这里核对所有来源、上下文
        和实际UTF8上界，再把纯元数据绑定父任务。正文只保留在本次Work请求。
        """
        from dataclasses import replace

        if not self.sources_preflight(work):
            return None
        row, item = self._active(work)
        if item is None:
            return None
        messages = self.access.chat_context(
            row["conversation_id"], row["message_id"], int(item.snapshot["max_input_bytes"])
        )
        # 召回返回值是进程内材料，不是新的授权依据。重新从已完成尝试和当前
        # 工作区读回完整正文，防止元数据未变却替换摘录后进入模型请求。
        from app.modules.semantic_memory.public import saved_results

        try:
            current_rows = saved_results(self.s, self.actor, work.run_id, messages[-1]["content"][:2000])
        except ExecutionError:
            return None
        if rows != current_rows:
            return None
        refs, excerpts = self.evidence.prepare(
            messages[-1]["content"],
            use_knowledge=bool(item.snapshot.get("use_knowledge")),
            use_company_profile=bool(item.snapshot.get("use_company_profile")),
            memory_rows=rows,
        )
        if not self.evidence.valid(refs):
            return None
        outbound = with_evidence(messages, excerpts)
        request = ChatRequest(
            tuple([work.request.messages[0]] + [ChatMessage(x["role"], x["content"]) for x in outbound]),
            work.request.max_output_tokens,
        )
        count = sum(len(m.content.encode("utf-8")) + 32 for m in request.messages) + 512
        if (
            count > int(item.snapshot["max_input_bytes"])
            or count
            + request.max_output_tokens
            + (SUPPLEMENT_BYTES + 80 if item.snapshot.get("sources") else 0)
            > item.reserved_tokens
        ):
            return None
        snapshot = {**item.snapshot, "evidence": refs, "semantic_completed": True}
        item.snapshot = snapshot
        self.s.flush()
        return replace(work, request=request, snapshot=snapshot)

    def fail_semantic(self, work: Work) -> None:
        row, item = self._active(work)
        if item is not None and not item.snapshot.get("model_dispatched"):
            self.cancel(row)
            self.runs.transition(work.run_id, "failed", "semantic_result_unavailable")

    @staticmethod
    def clear_source_intent(item: ChatExecution) -> None:
        """终态只保留文件引用和安全状态；清理公开关键词、签名批次与轮询时间。"""
        snapshot = dict(item.snapshot)
        if sources := snapshot.get("sources"):
            snapshot["sources"] = {"document_id": sources.get("document_id")}
            if status := snapshot.get("source_status"):
                snapshot["source_status"] = {
                    k: "stopped" if v in {"pending", "processing"} else v for k, v in status.items()
                }
            for field_name in ("document_job", "poll_after", "poll_count"):
                snapshot.pop(field_name, None)
            item.snapshot = snapshot

    def source_timeout(self, run_id: str, row: dict[str, Any], item: ChatExecution) -> None:
        status = {**item.snapshot["source_status"], "document": "failed"}
        item.snapshot = {**item.snapshot, "source_status": status}
        self.cancel(row)
        self.runs.transition(run_id, "failed", "external_sources_failed")

    def _active(self, work: Work) -> tuple[dict[str, Any], ChatExecution | None]:
        """取得所有者锁后重读任务与执行快照，统一拦住旧领取者和已接管的回调。

        事件版本会随片段和停止请求前进，不能代替领取代次。允许跨日回传用量，
        但工作项只能对应库中冻结的原日；进入核对后不再由执行者认领或改账。
        """
        self.access.store.lock()
        row, item = self.runs.get(work.run_id), self.execution(work.run_id)
        if (
            item is None
            or item.usage_state != "held"
            or item.quota_day != work.quota_day
            or row["status"] not in {"running", "stopping"}
            or item.snapshot.get("lease_version", row["version"]) != work.version
        ):
            return row, None
        return row, item

    def stop(self, row: dict[str, Any]) -> dict[str, Any]:
        """运行中仅记录停止请求，不宣称厂商已取消或费用为零。

        Worker 在下一片段/返回处关闭迭代器并按实际 usage 收口；进程失联仍由
        原领取超时逻辑进入 review。不能在 HTTP 中直接释放已发送的预留。
        """
        item = self.execution(row["id"])
        if item is None or item.usage_state != "held":
            return row
        item.snapshot = {**item.snapshot, "cancel_requested": True}
        return self.runs.transition(row["id"], "stopping", "stop_requested")

    def progress(
        self,
        work: Work,
        answer: str,
        refs: list[dict[str, Any]] | None = None,
        status: dict[str, str] | None = None,
    ) -> bool:
        """短事务持久化临时累计正文；不写历史消息、不结账、不持锁等待下一片段。

        先逐次重验身份、来源及授权。暂存正文沿用 ChatRun 的清理路径；读取时
        再复核。中断/未知/停止时终态清空该临时值，不能以片段冒充完整回答。
        """
        row, item = self._active(work)
        if item is None or row["status"] != "running" or item.snapshot.get("cancel_requested"):
            return False
        try:
            self.access.writable()
            messages = self.access.chat_context(
                row["conversation_id"], row["message_id"], int(item.snapshot["max_input_bytes"])
            )
            valid = (
                processing_identity_active(self.s, self.actor)
                and item.snapshot["processing_stamp"] == self.access.processing_stamp()
                and item.snapshot["context_digest"] == digest_context(messages)
                and self.evidence.valid(item.snapshot.get("evidence", []))
                and self.source_active(item.snapshot)
            )
        except WorkspaceError:
            return False
        if not valid:
            return False
        selected = refs if refs is not None else item.snapshot.get("evidence", [])
        if status is not None:
            item.snapshot = {**item.snapshot, "source_status": status, "result_evidence": selected}
        self.runs.transition(work.run_id, "running", None, checked_answer(answer, selected))
        self.s.flush()
        return True

    def sources_preflight(self, work: Work, *, model_dispatch: bool = False) -> bool:
        """每个出站步骤前核对当前授权、引用和原件；也用于仅本地档案/记忆的模型发送。

        所有引用只在短事务内复核，不把网络等待放在锁内。提交后的新变更不能
        追回已发出的字节，但终结和读取还会复核，不能把旧资料派生回答外显。
        """
        row, item = self._active(work)
        if item is None or row["status"] != "running" or work.quota_day != now().date().isoformat():
            return False
        try:
            self.access.writable()
            self.access.check(row["conversation_id"])
            intent = item.snapshot.get("sources")
            if intent is not None:
                config = source_config(self.actor.tenant_id, self.s)
                if (
                    not isinstance(intent, dict)
                    or not config.supports(intent)
                    or config.stamp(intent) != item.snapshot.get("source_routes")
                ):
                    return False
            policy = load_policy()
            messages = self.access.chat_context(
                row["conversation_id"],
                row["message_id"],
                int(item.snapshot["max_input_bytes"]),
            )
            if (
                not processing_identity_active(self.s, self.actor)
                or not policy.enabled
                or self.actor.tenant_id not in policy.allowed_tenants
                or self.access.processing_stamp() != item.snapshot["processing_stamp"]
                or digest_context(messages) != item.snapshot["context_digest"]
                or not self.evidence.valid(item.snapshot["evidence"])
                or not self.source_active(item.snapshot)
            ):
                return False
            with platform_scope(self.s):
                if self.quota(item.quota_day).review_count:
                    return False
            # 默认路由、模型版本、密钥及允许主机改变时不沿用内存中的旧值。
            if chat_key(self.s, item.snapshot) != work.api_key:
                return False
            if model_dispatch:
                # 提交后模型才取得发送权。若随后失联，账务需核对；此前
                # 中断则确定模型未调用。只写标记，不能保存外部材料正文。
                # 等待额度锁、校验路由也可能跨日，以实际发放许可时刻再判一次。
                dispatched_at = now()
                if (
                    item.snapshot.get("model_dispatched")
                    or item.quota_day != dispatched_at.date().isoformat()
                ):
                    return False
                item.snapshot = {**item.snapshot, "model_dispatched": True}
                run = self.s.get(ChatRun, work.run_id)
                if run is not None:
                    run.updated_at = dispatched_at
                self.s.flush()
                self.dispatch_deadline = dispatched_at + WORKER_TIMEOUT
            return True
        except (WorkspaceError, VaultUnavailable):
            return False

    def cancel_before_model(self, work: Work) -> None:
        """档案/记忆出站前复核失败，确认模型未发送，释放预留且不创建重试任务。"""
        row, item = self._active(work)
        if item is not None and not item.snapshot.get("model_dispatched"):
            self.cancel(row)
            self.runs.transition(work.run_id, "cancelled", "execution_preflight_failed")

    def defer_document(self, work: Work, job: ProviderJob) -> None:
        """完整提交或状态查询后才续排；来源正文和签名地址绝不持久化。"""
        row, item = self._active(work)
        if item is None or item.snapshot.get("model_dispatched"):
            return
        if row["status"] == "stopping":
            self.cancel_before_model(work)
            return
        snap = item.snapshot
        item.snapshot = {
            **snap,
            "document_job": job.job_id,
            "poll_count": int(snap.get("poll_count", 0)) + int(bool(snap.get("document_job"))),
            "poll_after": (now() + timedelta(seconds=POLL_SECONDS)).isoformat(),
            "source_status": {**snap["source_status"], "document": "processing"},
        }
        self.runs.transition(work.run_id, "queued", None)

    def fail_sources(self, work: Work, code: str, status: dict[str, str]) -> None:
        """模型尚未发送，释放模型帮豆预留；不推断外部服务是否已收到请求。"""
        row, item = self._active(work)
        if item is None or item.snapshot.get("model_dispatched"):
            return
        item.snapshot = {**item.snapshot, "source_status": status}
        self.cancel(row)
        self.runs.transition(work.run_id, "cancelled" if row["status"] == "stopping" else "failed", code)

    def source_active(self, snapshot: dict[str, Any]) -> bool:
        if not current_skill(self.s, self.actor, snapshot):
            return False
        file_id = snapshot.get("sources", {}).get("document_id")
        if not file_id:
            return True
        ref = self.files.reference(file_id)
        return ref is not None and ref.size_bytes == snapshot.get("document_size")

    def cancel_before_send_on_day_change(self, work: Work) -> None:
        """仅由持有领取结果且确认尚未调用厂商的 worker 使用。

        补上领取事务提交与开始请求之间的跨日窗口。版本匹配后才释放原预留；
        已被中断恢复标为待核对的任务绝不误释放或覆盖终态。
        """
        row, item = self._active(work)
        if item is not None and not item.snapshot.get("model_dispatched"):
            self.cancel(row)
            self.runs.transition(work.run_id, "cancelled", "quota_day_rolled_over")

    def finish(
        self,
        work: Work,
        result: ChatResult | None,
        error_code: str | None = None,
        *,
        source_refs: list[dict[str, Any]] | None = None,
        source_status: dict[str, str] | None = None,
    ) -> None:
        """结果事务先结用量再发布答案；重复/迟到结果不覆盖已收口状态。

        外发失败、usage缺失或超过预留时保留held并标review。撤回/注销/源删除后
        仍记录必要用量但不保存正文。发送已开始后撤回不能撤销厂商已收到的请求。
        """
        row, item = self._active(work)
        if item is None:
            return
        stopped = row["status"] == "stopping" or bool(item.snapshot.get("cancel_requested"))
        can_publish = not stopped and processing_identity_active(self.s, self.actor)
        try:
            self.access.writable()
            self.access.check(row["conversation_id"])
            # 网络期间问题可能被删除/修改，或授权撤回后重新同意；重新同意
            # 只授权新任务，不允许旧结果再次出现。用量仍按真实返回单独收口。
            messages = self.access.chat_context(
                row["conversation_id"], row["message_id"], int(item.snapshot["max_input_bytes"])
            )
            if (
                item.snapshot.get("processing_stamp") != self.access.processing_stamp()
                or digest_context(messages) != item.snapshot["context_digest"]
                or not self.evidence.valid(item.snapshot.get("evidence", []))
                or not self.source_active(item.snapshot)
            ):
                can_publish = False
        except WorkspaceError:
            can_publish = False
        known = bool(
            result is not None and result.input_tokens is not None and result.output_tokens is not None
        )
        total = (result.input_tokens or 0) + (result.output_tokens or 0) if result else 0
        if result:
            item.input_tokens, item.output_tokens = result.input_tokens, result.output_tokens
        within_limit = bool(
            result is not None
            and result.output_tokens is not None
            and result.output_tokens <= int(item.snapshot["max_output_tokens"])
        )
        if known and within_limit and total <= item.reserved_tokens:
            with platform_scope(self.s):
                quota = self.quota(item.quota_day)
                quota.reserved_tokens -= item.reserved_tokens
                quota.used_tokens += total
                self.s.flush()
            points = points_for(total, int(item.snapshot["tokens_per_point"]))
            self.budget.finish(work.run_id, item.budget_id, points)
            item.usage_state, item.settled_points = "settled", points
            status, code = "completed", None
        else:
            item.usage_state = "review"
            with platform_scope(self.s):
                quota = self.quota(item.quota_day)
                quota.review_count += 1
                self.s.flush()
            status, code = "unknown", error_code or "usage_review_required"
        # 未通过用量校验的结果只留待核对数据，不能写入任务或会话正文。
        refs = source_refs if source_refs is not None else item.snapshot.get("evidence", [])
        answer = (
            checked_answer(result.text, refs)
            if status == "completed" and can_publish and result and result.text.strip()
            else None
        )
        if status == "completed" and not answer and can_publish:
            status, code = "failed", "empty_provider_answer"
        sourced = bool(item.snapshot.get("sources"))
        if answer and not refs and not sourced:
            self.access.append_answer(row["conversation_id"], answer)
        # 含资料的答案只由本任务交付；旧消息、匿名分享及后续自动历史读取
        # 不具备逐来源复核，所以不能复制该正文到这些存储路径。
        if not can_publish:
            status, code = (
                "cancelled" if item.usage_state == "settled" else "unknown",
                "stop_requested_usage_unknown"
                if stopped and item.usage_state == "review"
                else ("cancelled" if stopped else "source_or_consent_unavailable"),
            )
        if source_status is not None:
            item.snapshot = {
                **item.snapshot,
                "source_status": source_status,
                "result_evidence": refs if answer and can_publish else [],
            }
        self.clear_source_intent(item)
        self.runs.transition(work.run_id, status, code, answer)
        self.s.flush()

    def visible(self, row: dict[str, Any]) -> dict[str, Any]:
        """只读展示再次校验来源和同意代次；过期资料和答案一并抑制。"""
        if not (item := self.execution(row["id"])):
            return row
        if "source_status" in item.snapshot:
            row = {**row, "source_status": item.snapshot["source_status"]}
        if not row["answer"]:
            return row
        if row["status"] == "running":
            try:
                self.access.writable()
                current = self.access.chat_context(
                    row["conversation_id"], row["message_id"], int(item.snapshot["max_input_bytes"])
                )
                if (
                    not processing_identity_active(self.s, self.actor)
                    or self.access.processing_stamp() != item.snapshot["processing_stamp"]
                    or digest_context(current) != item.snapshot["context_digest"]
                    or not self.source_active(item.snapshot)
                ):
                    return {
                        **row,
                        "answer": None,
                        "evidence": [],
                        "error_code": "source_or_consent_unavailable",
                    }
            except WorkspaceError:
                return {**row, "answer": None, "evidence": [], "error_code": "source_or_consent_unavailable"}
        local = item.snapshot.get("evidence", [])
        refs = item.snapshot.get("result_evidence", local)
        if not refs and not item.snapshot.get("sources") and not item.snapshot.get("capability_skill"):
            return row
        if (
            item.snapshot.get("processing_stamp") == self.access.processing_stamp()
            and self.evidence.valid(local)
            and self.source_active(item.snapshot)
        ):
            return {**row, "evidence": self.evidence.public(refs)}
        return {**row, "answer": None, "error_code": "source_or_consent_unavailable", "evidence": []}

    def usage(self, row: dict[str, Any]) -> dict[str, Any]:
        """本人任务的正向白名单；不返回Key/密文/预算ID/上下文摘要/平台日额度。"""
        item = self.execution(row["id"])
        if item is None:
            return {
                "state": "not_admitted",
                "input_tokens": None,
                "output_tokens": None,
                "reserved_points": 0,
                "settled_points": None,
                "prompt_version": None,
                "pricing_version": None,
            }
        return {
            "state": item.usage_state,
            "input_tokens": item.input_tokens,
            "output_tokens": item.output_tokens,
            "reserved_points": int(item.snapshot["reserved_points"]),
            "settled_points": item.settled_points,
            "prompt_version": item.snapshot["prompt_version"],
            "pricing_version": item.snapshot["pricing_version"],
        }
