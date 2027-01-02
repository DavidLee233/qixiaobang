"""任务会计应用：阶段预留、发送许可、实际用量结算和未知费用保留。

和执行意图/宿主投影共用事务；供应商调用在事务之外。会议先原子保障ASR及
后续纪要最大输入预算，避免只够转写却无法继续纪要。每次尝试独立budget_id，
没有复用整个task_id导致第二阶段或显式重试重复结算的路径。
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.commerce.public import UsageBudget
from app.modules.commerce.domain import CommerceError
from app.modules.task_execution.domain import ExecutionError, Work, now, require
from app.modules.task_execution.handlers import Providers, chat_request
from app.modules.task_execution import report
from app.providers.chat import ChatRequest
from app.providers.retrieval import EmbeddingRequest, RerankRequest
from .infrastructure import Store, charge_view
from .models import TaskCharge
from .policy import MANAGED_PROVIDER, Policy, load_policy, points_for
from .runtime import ModelRuntime, Runtime

OPEN = {"held", "dispatched", "review"}


@dataclass(frozen=True)
class CustomWork:
    """宿主用例签发的有界生成阶段，绝不直接从 HTTP/模型输出构造。

    kind/task_id/stage/lease_token 在预留时冻结并在每个后续动作核对。request
    仅在内存保留；source_fingerprint 必须覆盖宿主当前来源与授权代次。会计
    不替代宿主授权和租约，调用者须先持 workspace 本人锁，再调用本端口。
    此入口只复用原 TaskCharge、UTC token 池和 UsageBudget，不创建新余额。
    """

    kind: str
    task_id: str
    stage: str
    lease_token: str = field(repr=False)
    source_fingerprint: str = field(repr=False)
    request: ChatRequest | EmbeddingRequest | RerankRequest | None = field(default=None, repr=False)


# 只开放已具备宿主生命周期及运营结案的组合。新增宿主时须同时补其公开
# close_usage/鉴权和测试，不能用任意字符串把普通任务变成无宿主的收费任务。
CUSTOM_STAGES = {stage: stage for stage in ("memory_extraction", "memory_embedding", "memory_rerank")}


class Accounting:
    def __init__(
        self,
        session: Session,
        actor: Principal,
        runtime: Runtime | None = None,
        clock: Callable[[], datetime] = now,
    ):
        self.s, self.actor, self.clock = session, actor, clock
        self.store, self.budget = Store(session, actor), UsageBudget(session, actor)
        self.runtime = runtime or ModelRuntime()

    def policy(self) -> Policy:
        policy = load_policy()
        require(policy.enabled and self.actor.tenant_id in policy.allowed_tenants, "task_not_authorized")
        return policy

    def _quota_day(self) -> str:
        """技术池一律用 UTC 自然日。兼容旧注入时钟的无时区 UTC 值，不借用主机时区。"""
        instant = self.clock()
        if instant.tzinfo is not None:
            instant = instant.astimezone(UTC)
        return instant.date().isoformat()

    def lock_pools(self, task_id: str) -> str:
        """账户锁之后按(日、单位)顺序锁全组技术池，避免转写/纪要反向锁死。

        转写预留同时涉及音频与token；失败收尾可能先处理音频再释放纪要。
        不同企业的账户锁互不排斥，因此必须在任何技术池变更前统一锁序。
        跨日续跑同时锁原日与当日，结案仍只核销原日，不移动历史用量。返回
        本组加锁时的日期，避免在多个阶段分别读取时钟，把同组预留拆到两天。
        """
        day = self._quota_day()
        days = {day}
        days.update(row.quota_day for row in self.store.charges(task_id) if row.state in OPEN)
        for pool_day in sorted(days):
            for unit in ("audio_ms", "request", "token"):
                self.store.quota(pool_day, unit)
        return day

    def lock_cleanup_pools(self) -> None:
        """整批清理先锁账户及全部日期池，调用者必须已持有本人的作用域锁。

        清理按任务 UUID 分页，单任务内部排序不能保证跨任务日期的锁序：先处理
        新日再补旧日，仍可能与其它主体的旧日/当日操作互相等待。本人锁稳定
        未关闭阶段集合，因此仅按固定租户/所有者查询去重日期，无须加载正文或
        依赖清理分页。账户锁之后按日期、audio_ms/request/token顺序一次锁齐
        历史日与当日的三种池，再允许任何收尾；文本清理也遵守相同全局锁序。

        不检查继续处理授权，撤回同意或注销后仍必须释放可证明未发送的预算并
        保留未知费用。没有未关闭阶段则不新建账户/空池；预锁异常交给外层事务
        回滚，不在此提交，也不能降级为部分清理。
        """
        days = self.store.open_days()
        if not days:
            return
        self.budget.lock()
        days.add(self._quota_day())
        for day in sorted(days):
            for unit in ("audio_ms", "request", "token"):
                self.store.quota(day, unit)

    def frozen(self, task_id: str, stage: str) -> dict[str, Any] | None:
        # 只取最早同阶段方案；显式重试不能静默采用新费率或另一模型接收方。
        return next((row.snapshot for row in self.store.charges(task_id) if row.stage == stage), None)

    def plan(self, work: Work, stage: str, policy: Policy) -> dict[str, Any]:
        previous = self.frozen(work.task_id, stage)
        if previous is not None:
            self.runtime.validate(self.s, stage, previous["route"])
            # source_index 属于单段预算绑定，不是可变费率/接收方；后续段复用
            # 原路由、价格和完整来源指纹，再单独附加自己的冻结顺序号。
            return {
                key: value
                for key, value in previous.items()
                if key not in {"source_index", "report_section_index"}
            }
        route = self.runtime.snapshot(self.s, stage)
        require(route is not None, "asr_not_ready" if stage == "transcribe" else "model_not_ready")
        assert route is not None
        self.runtime.validate(self.s, stage, route)
        unit = "audio_ms" if stage == "transcribe" else "token"
        price = policy.audio_ms_per_point if unit == "audio_ms" else policy.tokens_per_point
        limit = policy.daily_audio_ms if unit == "audio_ms" else policy.daily_tokens
        require(price > 0 and limit > 0, "task_budget_not_configured")
        return {
            "route": route,
            "unit": unit,
            "units_per_point": price,
            "pricing_version": policy.version,
            "max_output_tokens": policy.max_output_tokens,
            "max_input_bytes": policy.max_input_bytes,
            "source_fingerprint": work.snapshot.fingerprint(),
        }

    @staticmethod
    def input_units(work: Work) -> int:
        request = chat_request(work)
        # 字节加协议余量保守预留，不宣称是真实tokenizer；实际超额进入人工核对。
        return sum(len(message.content.encode("utf-8")) + 32 for message in request.messages) + 512

    def create_charge(
        self,
        work: Work | CustomWork,
        stage: str,
        plan: dict[str, Any],
        units: int,
        limit: int,
        *,
        bind: bool,
        pool_day: str | None = None,
    ) -> TaskCharge:
        existing = next(
            (
                row
                for row in self.store.charges(work.task_id)
                if row.stage == stage
                and row.state == "held"
                and row.lease_token is None
                and row.snapshot.get("source_index") == plan.get("source_index")
                and row.snapshot.get("report_section_index") == plan.get("report_section_index")
            ),
            None,
        )
        if existing is not None:
            require(existing.snapshot == plan, "task_plan_changed")
            quota = self.store.quota(existing.quota_day, existing.unit)
            require(not quota.review_count, "task_usage_review_required")
            require(quota.reserved_units + quota.used_units <= limit, "task_daily_budget_exhausted")
            existing.lease_token = work.lease_token if bind else None
            existing.version += int(bind)
            self.store.flush()
            return existing
        # 旧预留沿用上面的原日，不换池、不再次占款。新预留只使用本次已预锁的
        # 日期；即便等待期间过了零点，发送前仍须通过独立的最终日期检查。
        unit, day = str(plan["unit"]), pool_day or self._quota_day()
        quota = self.store.quota(day, unit)
        require(
            not quota.review_count and quota.reserved_units + quota.used_units + units <= limit,
            "task_daily_budget_exhausted",
        )
        amount = points_for(units, int(plan["units_per_point"]))
        identifier = str(uuid4())
        budget_id = self.budget.reserve(identifier, amount)
        quota.reserved_units += units
        row = TaskCharge(
            id=identifier,
            tenant_id=self.actor.tenant_id,
            owner_id=self.actor.user_id,
            task_id=work.task_id,
            stage=stage,
            lease_token=work.lease_token if bind else None,
            budget_id=budget_id,
            unit=unit,
            quota_day=day,
            reserved_units=units,
            reserved_points=amount,
            snapshot=plan,
            state="held",
            version=1,
        )
        self.s.add(row)
        self.store.flush()
        return row

    def reserve(self, work: Work) -> Work:
        """先检全部路由/价格，再以savepoint原子预留；余额不足无孤儿技术额度。

        上层会保留明确blocked任务，但本方法失败的预算、账户创建和阶段预留全部
        回滚。外层宿主保存失败则连同savepoint成功部分一起回滚。
        """
        require(
            work.provider_key == MANAGED_PROVIDER
            and work.stage in {"report", "transcribe", "minutes", "intelligence"},
            "task_provider_not_authorized",
        )
        policy = self.policy()
        plan = self.plan(work, work.stage, policy)
        require(plan["source_fingerprint"] == work.snapshot.fingerprint(), "source_or_authorization_changed")
        prepared = replace(work, max_output_tokens=int(plan["max_output_tokens"]))
        if work.stage == "report" and work.checkpoint is not None:
            return self.reserve_report(prepared, plan, policy)
        # voice是ASR-only：没有后续纪要意图，因此不能要求Chat路由或预留token费用。
        # kind由执行器的持久Run签发；旧Work缺省kind沿用原会议双阶段兼容行为。
        minutes = (
            self.plan(work, "minutes", policy)
            if work.stage == "transcribe" and work.kind != "voice"
            else None
        )
        if work.stage == "transcribe":
            units = work.snapshot.sources[work.audio_index].duration_ms
            require(type(units) is int and units > 0, "invalid_audio", 422)
            assert units is not None
        else:
            count = self.input_units(prepared)
            require(count <= int(plan["max_input_bytes"]), "task_input_too_large")
            units = count + prepared.max_output_tokens
        try:
            with self.s.begin_nested():
                self.budget.lock()
                pool_day = self.lock_pools(work.task_id)
                if minutes is not None:
                    # 转写正文尚不存在，先预留纪要允许输入的完整上界，不猜转写长度。
                    self.create_charge(
                        work,
                        "minutes",
                        minutes,
                        int(minutes["max_input_bytes"]) + int(minutes["max_output_tokens"]),
                        policy.daily_tokens,
                        bind=False,
                        pool_day=pool_day,
                    )
                if work.stage == "transcribe" and work.kind == "meeting" and len(work.snapshot.sources) > 1:
                    # 首次领取原子预留所有剩余原音，包含逐段向上取整费用及纪要。
                    # 每段是独立 TaskCharge/budget_id；只有当前段绑定本租约，未来
                    # 段 held 且无租约，无法据此发送。成功段已结算，不会再次创建。
                    # 后续领取只接续未完成的预留；中断时原 interrupt/release_pending
                    # 会释放未发送段，保留已结算/未知费用，仍用原唯一余额与技术池。
                    bound = None
                    for index in range(work.audio_index, len(work.snapshot.sources)):
                        duration = work.snapshot.sources[index].duration_ms
                        require(type(duration) is int and duration > 0, "invalid_audio", 422)
                        assert duration is not None
                        charge = self.create_charge(
                            prepared,
                            work.stage,
                            {**plan, "source_index": index},
                            duration,
                            policy.daily_audio_ms,
                            bind=index == work.audio_index,
                            pool_day=pool_day,
                        )
                        if index == work.audio_index:
                            bound = charge
                    assert bound is not None
                    row = bound
                else:
                    row = self.create_charge(
                        prepared,
                        work.stage,
                        plan,
                        units,
                        policy.daily_audio_ms if work.stage == "transcribe" else policy.daily_tokens,
                        bind=True,
                        pool_day=pool_day,
                    )
                require(row.lease_token == work.lease_token, "task_charge_conflict")
        except CommerceError:
            raise ExecutionError("insufficient_points") from None
        return prepared

    def reserve_report(self, work: Work, plan: dict[str, Any], policy: Policy) -> Work:
        """固定大纲的剩余章节一次原子预留，每章只绑定自己的发送租约。

        请求不带已生成正文，因此可在第一章前精确构造各章输入预算；不创造
        虚构中间成果。后续重建仅复用原路由、费率和计划摘要，已结算章不重发。
        任一章预算不足回滚整组新预留；失败/未知沿原收尾释放未发送章。
        """
        assert work.checkpoint is not None
        titles, current = report.state(work.checkpoint)
        binding = report.binding(work.checkpoint)
        require(
            plan.get("report_plan_digest", binding["report_plan_digest"]) == binding["report_plan_digest"],
            "task_plan_changed",
        )
        base = {**plan, "report_plan_digest": binding["report_plan_digest"]}
        try:
            with self.s.begin_nested():
                self.budget.lock()
                pool_day = self.lock_pools(work.task_id)
                for index in range(current, len(titles)):
                    request = chat_request(work, report_index=index)
                    count = sum(len(m.content.encode("utf-8")) + 32 for m in request.messages) + 512
                    require(count <= int(base["max_input_bytes"]), "task_input_too_large")
                    row = self.create_charge(
                        work,
                        "report",
                        {**base, "report_section_index": index},
                        count + work.max_output_tokens,
                        policy.daily_tokens,
                        bind=index == current,
                        pool_day=pool_day,
                    )
                    if index == current:
                        require(row.lease_token == work.lease_token, "task_charge_conflict")
        except CommerceError:
            raise ExecutionError("insufficient_points") from None
        return work

    def charge(self, work: Work | CustomWork) -> TaskCharge:
        row = self.store.by_token(work.lease_token)
        require(
            row is not None and row.task_id == work.task_id and row.stage == work.stage,
            "task_charge_not_found",
        )
        assert row is not None
        if isinstance(work, Work) and work.stage == "transcribe":
            require(row.snapshot.get("source_index", 0) == work.audio_index, "task_charge_conflict")
        if isinstance(work, Work) and work.stage == "report" and work.checkpoint is not None:
            require(
                all(row.snapshot.get(key) == value for key, value in report.binding(work.checkpoint).items()),
                "task_charge_conflict",
            )
        if isinstance(work, CustomWork):
            require(
                all(row.snapshot.get(key) == value for key, value in self.custom_binding(work).items()),
                "task_charge_conflict",
            )
            if work.request is not None:
                require(
                    row.snapshot.get("request_digest") == self.custom_request_digest(work),
                    "task_charge_conflict",
                )
        return row

    @staticmethod
    def custom_request_digest(work: CustomWork) -> str:
        from app.modules.task_execution.domain import digest

        request = work.request
        if isinstance(request, ChatRequest):
            require(work.stage == "memory_extraction", "task_charge_conflict")
            payload = {
                "messages": [(m.role, m.content) for m in request.messages],
                "max_output_tokens": request.max_output_tokens,
            }
        elif isinstance(request, EmbeddingRequest):
            require(work.stage == "memory_embedding", "task_charge_conflict")
            payload = {
                "model": request.model,
                "version": request.version,
                "dimensions": request.dimensions,
                "chunks": [(str(c.chunk_id), c.content, str(c.evidence)) for c in request.chunks],
            }
        elif isinstance(request, RerankRequest):
            require(work.stage == "memory_rerank", "task_charge_conflict")
            payload = {
                "query": request.query,
                "limit": request.limit,
                "chunks": [(str(c.chunk_id), c.content, str(c.evidence)) for c in request.candidates],
            }
        else:
            raise ExecutionError("task_charge_conflict")
        return digest(payload)

    @staticmethod
    def custom_binding(work: CustomWork) -> dict[str, str]:
        """冻结命名空间和宿主身份；不能凭另一个 task_id 或租约读取/结案费用。"""
        require(CUSTOM_STAGES.get(work.kind) == work.stage, "task_provider_not_authorized")
        require(
            all(isinstance(v, str) and 0 < len(v) <= 36 for v in (work.task_id, work.lease_token))
            and isinstance(work.source_fingerprint, str)
            and len(work.source_fingerprint) == 64,
            "task_charge_conflict",
        )
        return {
            "kind": work.kind,
            "task_id": work.task_id,
            "stage": work.stage,
            "source_fingerprint": work.source_fingerprint,
        }

    def reserve_custom(self, work: CustomWork) -> CustomWork:
        """领取租约的同事务预留；请求自身参与计量与冻结，不存正文。

        不复用 TaskExecution 的报告/会议快照或伪造宿主任务。相同租约重复调用
        只能取得相同冻结请求；宿主只能首次领取一次。savepoint 保证余额不足
        不遗留技术额度。原事务失败则宿主租约与账务一起回滚。
        """
        binding = self.custom_binding(work)
        policy = self.policy()
        request = work.request
        self.custom_request_digest(work)
        if isinstance(request, ChatRequest):
            require(request.max_output_tokens <= policy.max_output_tokens, "task_input_too_large")
            count = sum(len(m.content.encode("utf-8")) + 32 for m in request.messages) + 512
            output = request.max_output_tokens
        else:
            assert isinstance(request, (EmbeddingRequest, RerankRequest))
            chunks = request.chunks if isinstance(request, EmbeddingRequest) else request.candidates
            count = sum(len(c.content.encode("utf-8")) + 32 for c in chunks) + 512
            if isinstance(request, RerankRequest):
                count += len(request.query.encode("utf-8")) + 32
            output = 0
        require(count <= policy.max_input_bytes, "task_input_too_large")
        request_digest = self.custom_request_digest(work)
        old = self.store.charges(work.task_id)
        if any(row.stage == work.stage for row in old):
            row = self.charge(work)
            require(
                row.state == "held" and row.snapshot.get("request_digest") == request_digest,
                "task_charge_conflict",
            )
            return work
        route = self.runtime.snapshot(self.s, work.stage)
        require(route is not None, "model_not_ready")
        assert route is not None
        self.runtime.validate(self.s, work.stage, route)
        unit = route.get("usage_unit", "token") if work.stage != "memory_extraction" else "token"
        require(
            unit in {"token", "request"} and (work.stage == "memory_rerank" or unit == "token"),
            "task_charge_conflict",
        )
        price = policy.requests_per_point if unit == "request" else policy.tokens_per_point
        limit = policy.daily_requests if unit == "request" else policy.daily_tokens
        require(price > 0 and limit > 0, "task_budget_not_configured")
        plan = {
            **binding,
            "route": route,
            "unit": unit,
            "units_per_point": price,
            "pricing_version": policy.version,
            "max_output_tokens": output,
            "max_input_bytes": policy.max_input_bytes,
            "request_digest": request_digest,
        }
        try:
            with self.s.begin_nested():
                self.budget.lock()
                pool_day = self.lock_pools(work.task_id)
                self.create_charge(
                    work,
                    work.stage,
                    plan,
                    1 if unit == "request" else count + output,
                    limit,
                    bind=True,
                    pool_day=pool_day,
                )
        except CommerceError:
            raise ExecutionError("insufficient_points") from None
        return work

    def authorize_custom(self, work: CustomWork) -> None:
        """宿主重验租约/来源后调用；持久化 dispatched 提交后才可执行模型。

        已预留不等于永久许可；再次检查全局熔断、原日与当日限额和冻结接收方。
        跨 UTC 日不发送，避免把新日请求算入旧日；宿主按未发送收尾释放。
        """
        policy = self.policy()
        self.custom_request_digest(work)
        self.budget.lock()
        self.lock_pools(work.task_id)
        row = self.charge(work)
        require(row.state == "held", "task_charge_conflict")
        require(row.quota_day == self._quota_day(), "task_quota_day_changed")
        quota = self.store.quota(row.quota_day, row.unit)
        require(not quota.review_count, "task_usage_review_required")
        require(
            quota.reserved_units + quota.used_units
            <= (policy.daily_requests if row.unit == "request" else policy.daily_tokens),
            "task_daily_budget_exhausted",
        )
        self.runtime.validate(self.s, work.stage, row.snapshot["route"])
        self._dispatch(row)

    def _dispatch(self, row: TaskCharge) -> None:
        """把最后一次 UTC 日期核对放在写发送许可之前。

        锁等待或路由重验可能跨过零点。拒绝时仍为 held，宿主在同事务按未发送
        收尾；不得挪用新日额度，也不在此自动重试。许可后的回包按原日核账。
        """
        require(row.quota_day == self._quota_day(), "task_quota_day_changed")
        row.state, row.version = "dispatched", row.version + 1
        self.store.flush()

    def resolve_custom(self, work: CustomWork) -> Any:
        """只装配受控协议客户端；不发送、不把解密 Key 交给 SQL/队列/HTTP。"""
        self.policy()
        self.custom_request_digest(work)
        row = self.charge(work)
        require(row.state == "held", "task_charge_conflict")
        return self.runtime.resolve(self.s, work.stage, row.snapshot["route"])

    def finish_custom(self, work: CustomWork, usage: dict[str, Any] | None, error: str | None = None) -> str:
        """可靠用量与候选正确性分开；坏 JSON 也按有效计量结算，未知保留预留。"""
        self.charge(work)
        return self.finish(work, usage, error)

    def interrupt_custom(self, work: CustomWork) -> str:
        """取消/撤回/过期恢复无需新授权；仅处理精确绑定的原阶段，不重发。"""
        self.budget.lock()
        self.lock_pools(work.task_id)
        row = self.charge(work)
        if row.state == "held":
            self.settle(row, 0, 0)
        elif row.state == "dispatched":
            self.review(row)
        return row.state

    def authorize(self, work: Work) -> None:
        policy = self.policy()
        self.budget.lock()
        self.lock_pools(work.task_id)
        row = self.charge(work)
        require(row.state == "held", "task_charge_conflict")
        # 领取后其它执行可能进入未知。已有预留也不是永久发送授权，许可时重验熔断。
        # 转写前还须保证已预留的纪要仍可执行；不能仅检查音频池而忽略随后已被
        # 未知费用熔断的token池或已停用的纪要路由，导致只消耗转写费用却无法继续。
        for pending in self.store.charges(work.task_id):
            if pending.state not in OPEN:
                continue
            # 长会议跨 UTC 日不沿用旧日预留发送；只按许可前失败释放未发送
            # 预算，保留历史费用。本人可按允许状态手动重试并重新预留当日池。
            require(pending.quota_day == row.quota_day == self._quota_day(), "task_quota_day_changed")
            quota = self.store.quota(pending.quota_day, pending.unit)
            require(not quota.review_count, "task_usage_review_required")
            limit = policy.daily_audio_ms if pending.unit == "audio_ms" else policy.daily_tokens
            require(quota.reserved_units + quota.used_units <= limit, "task_daily_budget_exhausted")
            self.runtime.validate(self.s, pending.stage, pending.snapshot["route"])
        require(
            row.snapshot["source_fingerprint"] == work.snapshot.fingerprint(),
            "source_or_authorization_changed",
        )
        self.runtime.validate(self.s, work.stage, row.snapshot["route"])
        self._dispatch(row)

    @staticmethod
    def observed(row: TaskCharge, usage: dict[str, Any] | None) -> int | None:
        fields = (
            ("request_count",)
            if row.unit == "request"
            else ("audio_ms",)
            if row.unit == "audio_ms"
            else ("input_tokens", "output_tokens")
        )
        if usage is None or set(usage) != set(fields):
            return None
        for name in fields:
            value = usage[name]
            if value is not None and (type(value) is not int or not 0 <= value <= 10**12):
                return None
        for name in fields:
            setattr(row, name, usage[name])
        return None if any(usage[name] is None for name in fields) else sum(usage[name] for name in fields)

    def review(self, row: TaskCharge) -> None:
        if row.state not in OPEN or row.state == "review":
            return
        quota = self.store.quota(row.quota_day, row.unit)
        quota.review_count += 1
        row.state, row.version = "review", row.version + 1
        self.store.flush()

    def settle(self, row: TaskCharge, units: int, points: int) -> None:
        """只改原预留日/原预算，实际技术用量完整保留；客户扣费不超过冻结预留。"""
        require(row.state in OPEN, "task_charge_conflict")
        quota = self.store.quota(row.quota_day, row.unit)
        require(
            quota.reserved_units >= row.reserved_units and (row.state != "review" or quota.review_count > 0),
            "task_usage_inconsistent",
        )
        quota.reserved_units -= row.reserved_units
        quota.used_units += units
        quota.review_count -= int(row.state == "review")
        self.store.flush()
        self.budget.finish(row.id, row.budget_id, points)
        row.settled_points, row.state, row.version = (
            points,
            "settled" if points else "released",
            row.version + 1,
        )
        self.store.flush()

    def release_pending(self, task_id: str, *, except_id: str | None = None) -> None:
        for other in self.store.charges(task_id):
            if other.id != except_id and other.state == "held" and other.lease_token is None:
                self.settle(other, 0, 0)

    def finish(self, work: Work | CustomWork, usage: dict[str, Any] | None, error: str | None) -> str:
        self.budget.lock()
        row = self.charge(work)
        # review 对运营核销仍开放，对执行端已经关闭。迟到用量即使完整也不能
        # 改写原始观测、减少熔断计数或绕过只追加的人工回执。重放不创建新日池。
        if row.state not in {"held", "dispatched"}:
            return row.state
        self.lock_pools(work.task_id)
        if row.state == "held":
            # 从未提交发送许可；本地构造/配置失败可证明没有执行。
            self.settle(row, 0, 0)
            self.release_pending(work.task_id)
            return row.state
        units = self.observed(row, usage)
        points = None if units is None else points_for(units, int(row.snapshot["units_per_point"]))
        output_exceeded = row.output_tokens is not None and row.output_tokens > int(
            row.snapshot["max_output_tokens"]
        )
        if (
            units is None
            or units > row.reserved_units
            or points is None
            or points > row.reserved_points
            or output_exceeded
        ):
            self.review(row)
            self.release_pending(work.task_id, except_id=row.id)
            return "review"
        self.settle(row, units, points)
        if error is not None:
            self.release_pending(work.task_id, except_id=row.id)
        return row.state

    def interrupt(self, task_id: str, token: str | None, dispatched: bool) -> str | None:
        """取消/租约恢复/删除收尾不要求继续授权；不能释放已经可能计费的阶段。"""
        rows = self.store.charges(task_id)
        active = [row for row in rows if row.state in OPEN]
        # 显式重试复用 task_id，但新租约的预算与旧尝试相互独立。旧超时通知
        # 不得释放新一轮已绑定其它租约的阶段组。不能只按 token 过滤：宿主
        # 清理、领取失败、转写已结但回写时来源撤回，都要释放未绑定的后续阶段。
        if not active or (token is not None and any(row.lease_token not in (None, token) for row in active)):
            return next((row.state for row in reversed(rows) if row.lease_token == token), None)
        self.budget.lock()
        self.lock_pools(task_id)
        for row in active:
            if row.state in {"dispatched", "review"}:
                self.review(row)
            else:
                self.settle(row, 0, 0)
        return "review" if any(row.state == "review" for row in active) else "released"

    def resolve_provider(self, work: Work) -> Providers:
        """只由worker在预留提交后调用；不把明文密钥放到Work/SQL/队列中。"""
        row = self.charge(work)
        self.policy()
        require(row.state == "held", "task_charge_conflict")
        result = self.runtime.resolve(self.s, work.stage, row.snapshot["route"])
        require(isinstance(result, Providers), "task_provider_not_authorized")
        assert isinstance(result, Providers)
        return result

    def details(self, task_id: str) -> list[dict[str, Any]]:
        return [charge_view(row) for row in self.store.charges(task_id)]
