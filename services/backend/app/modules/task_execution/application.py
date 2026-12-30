"""共用生命周期：短事务准入/领取/发送许可/终结，不在此层调用提供方。

publish 与意图更新同事务，宿主回写失败必须整体回滚。领取与发送许可分开，
能区分进程在外发许可前/后中断；许可后的不确定窗口宁可待核对，不能重复发送。
所有普通重试有次数上限，且不能换来源、同意代次或恢复未知任务。
"""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, TypeVar
from uuid import uuid4

from .domain import (
    KINDS,
    LEASE_SECONDS,
    MAX_ATTEMPTS,
    MEETING_SEGMENT_MAX_MS,
    VOICE_MAX_DURATION_MS,
    ExecutionError,
    Outcome,
    Run,
    Snapshot,
    SourceRef,
    Work,
    digest,
    now,
    require,
)
from .ports import Accounting, Store, TaskAccess
from . import report


_Result = TypeVar("_Result")


class _LeaseExpired(Exception):
    """仅用于退出本次写入的保存点，绝不把数据库或宿主失败转换为超时。"""


class Service:
    def __init__(
        self,
        store: Store,
        access: TaskAccess,
        clock: Callable[[], datetime] = now,
        accounting: Accounting | None = None,
    ):
        self.store, self.access, self.clock = store, access, clock
        # 纯生命周期单测可以显式注入空端口；公开SQL门面默认装配真实账务守卫。
        self.accounting = accounting

    @staticmethod
    def view(run: Run) -> dict[str, Any]:
        """兼容既有六态列表；unknown 对旧客户端投影 blocked，并保留真实执行态。

        result 仅来自经校验且成功终结的提供方成果；用量未知不写成 0。lease、
        指纹、原文和 checkpoint 不进入公开投影。workspace.version 由宿主维护。
        """
        progress = None
        if run.kind == "report" and run.checkpoint is not None:
            plan, index = report.state(run.checkpoint)
            progress = {"completed": index, "total": len(plan)}
        elif run.kind == "report" and run.result is not None:
            progress = run.result.get("report_generation")
        return {
            "id": run.id,
            "kind": run.kind,
            "status": "blocked" if run.status == "unknown" else run.status,
            "execution_status": run.status,
            "execution_version": run.version,
            "attempt": run.attempt,
            "title": run.title,
            "stage": run.stage,
            "blocked_reason": run.error_code,
            "result": deepcopy(run.result),
            "retry_allowed": run.retry_allowed
            and run.attempt < MAX_ATTEMPTS
            and run.status in {"blocked", "failed"},
            "usage_state": run.usage_state,
            **({"audio_segment_count": len(run.sources)} if run.kind == "meeting" else {}),
            **({"report_progress": deepcopy(progress)} if progress is not None else {}),
        }

    def save(self, run: Run) -> dict[str, Any]:
        """先 CAS 本模块，后同事务回写宿主；任何异常都不可提交部分状态。"""
        previous = run.version
        run.version += 1
        self.store.save(run, previous)
        view = self.view(run)
        self.access.publish(run.id, view)
        return view

    def capture(self, run: Run) -> Snapshot:
        snapshot = self.access.capture(run.kind, run.sources)
        snapshot.validate_for(run.kind, run.sources)
        if run.fingerprint is not None:
            # 初次选材尚无可信时长；仅允许第一次领取前补齐服务器探测数据。授权、
            # 来源版本和文件大小仍必须完全相同。已领取/已外发任务不能走此分支。
            pending = (
                run.kind in {"meeting", "voice"}
                and run.stage == "transcribe"
                and run.attempt == 0
                and not run.dispatched
                and run.status in {"queued", "blocked"}
                and self.admission_fingerprint(run, snapshot) == run.fingerprint
            )
            require(snapshot.fingerprint() == run.fingerprint or pending, "source_or_authorization_changed")
        if run.result is not None and run.result.get("judgment", {}).get("rule_version") == "baseline-v1":
            # 比较正文含历史前值，因此读取/维护也必须重验前值原任务及其原来源。
            # 不递归遍历更早比较链：本次用到的是上一任务的独立当前网页观察，
            # 而不是上一任务的变化结论；最多64个原任务，避免无限依赖链。
            for previous in {item["comparison"]["previous_task_id"] for item in run.result["items"]}:
                self.verify_baseline(previous)
        return snapshot

    def verify_baseline(self, task_id: str) -> None:
        """私有历史观察重新授权；不读取其它主体，不申请费用或执行外部IO。"""
        previous = self.store.get(task_id)
        require(
            previous.kind == "intelligence"
            and previous.status == "succeeded"
            and previous.result is not None,
            "baseline_unavailable",
        )
        snapshot = self.access.capture(previous.kind, previous.sources)
        snapshot.validate_for(previous.kind, previous.sources)
        require(previous.fingerprint == snapshot.fingerprint(), "baseline_unavailable")

    @staticmethod
    def admission_fingerprint(run: Run, snapshot: Snapshot) -> str:
        """只忽略创建时尚未探测的段；已知时长不能借首次预检被悄悄替换。

        新任务在既有私有检查点记录缺失段号；旧任务没有该字段时继续使用原
        pending指纹规则，避免新增JSON字段破坏既有任务。此信息不授予出站。
        """
        missing = (run.checkpoint or {}).get("pending_audio_indices")
        if missing is None:
            return snapshot.fingerprint(pending_audio=True)
        require(
            isinstance(missing, list)
            and all(type(i) is int and 0 <= i < len(snapshot.sources) for i in missing),
            "invalid_checkpoint",
        )
        return replace(
            snapshot,
            sources=tuple(
                replace(source, duration_ms=None) if index in missing else source
                for index, source in enumerate(snapshot.sources)
            ),
        ).fingerprint()

    @staticmethod
    def freeze_admission(run: Run, snapshot: Snapshot) -> None:
        """冻结原有证据；仅为当时缺失的探测结果保留一次补齐窗口。"""
        if run.kind in {"meeting", "voice"}:
            missing = [index for index, source in enumerate(snapshot.sources) if source.duration_ms is None]
            # 单源、全部已知及全部缺失沿原指纹即可；只有混合清单需要额外私有掩码。
            if 0 < len(missing) < len(snapshot.sources):
                run.checkpoint = {**(run.checkpoint or {}), "pending_audio_indices": missing}
        run.fingerprint = snapshot.fingerprint()

    def audio_candidate(self, task_id: str) -> Snapshot | None:
        """预检只读授权意图；不领取、不预留、不读文件，重复/终态任务不做音频IO。"""
        self.access.lock()
        run = self.store.get(task_id)
        if run.status != "queued" or run.kind not in {"meeting", "voice"} or run.stage != "transcribe":
            return None
        return self.capture(run)

    def audio_segment_index(self, task_id: str) -> int:
        """预检组合根读取持久游标；只读、不授予发送，不接收客户端覆盖值。

        调用方应在取得 audio_candidate 的同一短事务调用；随后仍需重验当前
        游标与完整来源，不能让并发 worker 为另一个已完成段签发读取闭包。
        """
        self.access.lock()
        run = self.store.get(task_id)
        index = (run.checkpoint or {}).get("completed_sources", 0)
        require(type(index) is int and 0 <= index < len(run.sources), "invalid_checkpoint")
        assert isinstance(index, int)
        return index

    def check_audio_duration(self, task_id: str, duration_ms: int) -> None:
        """探测后的短事务准入；只接受worker计算的真实帧时长，不读文件。

        任务状态在同一作用域锁下重验，防止取消期间写探测结果或申请预算。
        短语音与会议共享原音来源，但60秒限制属于任务用途，不能把同一文件
        曾用于长会议解释成短语音已获授权。此处在remember之前拒绝超限。
        """
        self.access.lock()
        run = self.store.get(task_id)
        require(
            run.status == "queued" and run.kind in {"meeting", "voice"} and run.stage == "transcribe",
            "invalid_transition",
        )
        require(type(duration_ms) is int and duration_ms > 0, "invalid_audio", 422)
        if run.kind == "voice":
            require(duration_ms <= VOICE_MAX_DURATION_MS, "voice_duration_exceeded", 422)
        elif len(run.sources) > 1:
            require(duration_ms <= MEETING_SEGMENT_MAX_MS, "meeting_segment_duration_exceeded", 422)

    def playback_source(self, task_id: str) -> Snapshot:
        """只读回听的当前来源，不依赖生成结果或执行状态，不领取或改写任务。

        必须来自本人原有会议执行意图，且创建时已有授权指纹；不能通过宿主缓存、
        report 或临时传入文件 ID 取得原音。capture 复用身份、同意代次、来源版本
        及完整/首次领取前 pending 指纹检查。本方法只返回元数据，绝不读音频、
        写探测证据、冻结时长、预留预算或发布宿主投影；事务边界由回听用例控制。
        """
        self.access.lock()
        run = self.store.get(task_id)
        require(
            run.kind == "meeting"
            and 1 <= len(run.sources) <= 24
            and all(source.kind == "audio" for source in run.sources)
            and run.fingerprint is not None,
            "audio_not_found",
            404,
        )
        return self.capture(run)

    def fail_audio_preflight(self, task_id: str, code: str) -> None:
        """明确的许可前本地失败；并发取消/已经领取的任务不得被预检覆盖。"""
        self.access.lock()
        run = self.store.get(task_id)
        if run.status == "queued" and run.kind in {"meeting", "voice"} and run.stage == "transcribe":
            self.stop(run, code)

    def enqueue(
        self,
        *,
        task_id: str,
        kind: str,
        title: str,
        request_key: str,
        sources: tuple[SourceRef, ...] = (),
        provider_key: str | None = None,
        dedupe_scope: str = "default",
        report_sections: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """宿主已创建/找到稳定 Task 后同事务调用；只接服务器选择的来源引用。

        无 provider 保留原 blocked 原因，允许旧的仅标题入口继续工作；有 provider
        却未选择来源时明确 sources_required，不根据标题编造报告。提供方键只能
        来自受信路由，不能把 HTTP 中的任意厂商/凭据直接透传到本门面。
        """
        require(kind in KINDS, "invalid_kind", 422)
        require(isinstance(task_id, str) and 0 < len(task_id) <= 36, "invalid_task_id", 422)
        require(isinstance(title, str) and 0 < len(title.strip()) <= 200, "invalid_title", 422)
        require(isinstance(request_key, str) and 0 < len(request_key) <= 100, "invalid_request_key", 422)
        require(
            isinstance(sources, tuple)
            and len(sources) <= 64
            and all(isinstance(s, SourceRef) for s in sources),
            "invalid_sources",
            422,
        )
        require(len(set(sources)) == len(sources), "duplicate_sources", 422)
        require(
            provider_key is None or (isinstance(provider_key, str) and 0 < len(provider_key) <= 128),
            "invalid_provider_key",
            422,
        )
        require(isinstance(dedupe_scope, str) and 0 < len(dedupe_scope) <= 100, "invalid_dedupe_scope", 422)
        report.checked_plan(report_sections)
        require(
            not report_sections or (kind == "report" and dedupe_scope == "default"),
            "invalid_report_plan",
            422,
        )
        if report_sections:
            # 摘要随原幂等意图保留；即使成功后清掉检查点或注销去正文，相同键也
            # 不能换章节重新授予外发。名称/正文仍不进入幂等摘要或费用日志明文。
            dedupe_scope = "report-sections-v1:" + digest(report_sections)
        self.access.lock()
        old = self.store.find(kind, request_key)
        if old is not None:
            require(
                (old.id, old.title, old.sources, old.dedupe_scope) == (task_id, title, sources, dedupe_scope),
                "idempotency_conflict",
            )
            return self.get(old.id)
        run = Run(
            task_id,
            kind,
            title,
            request_key,
            sources,
            provider_key,
            dedupe_scope,
            stage="transcribe" if kind in {"meeting", "voice"} else kind,
        )
        if report_sections:
            run.checkpoint = report.initial(report_sections)
        if sources:
            # 即使来源被拒绝，也让宿主得到可见 blocked；基础设施错误继续抛出回滚。
            try:
                snapshot = self.capture(run)
                self.freeze_admission(run, snapshot)
                if provider_key is not None:
                    run.status, run.error_code = "queued", None
            except ExecutionError as exc:
                run.error_code, run.retry_allowed = exc.code, False
        elif provider_key is not None:
            run.error_code, run.retry_allowed = "sources_required", False
        self.store.insert(run)
        view = self.view(run)
        self.access.publish(run.id, view)
        return view

    def get(self, task_id: str) -> dict[str, Any]:
        """带结果查询重新验源；来源变化时隐藏成果，不泄露旧正文或转写。

        这是公开结果读取门面，宿主不能绕过它直接返回缓存 result。读时隐藏
        不修改执行事实；删除/注销时另调用 purge 清理实际持久正文。
        """
        run = self.store.get(task_id)
        view = self.view(run)
        if run.result is not None:
            try:
                self.capture(run)
            except ExecutionError as exc:
                view.update(status="blocked", blocked_reason=exc.code, result=None, retry_allowed=False)
        return view

    def pending(self, limit: int = 20) -> list[str]:
        """供主会现有单调度器按受信主体补扫；只读 ID，禁止无界跨主体取任务。"""
        require(type(limit) is int and 1 <= limit <= 100, "invalid_limit", 422)
        return self.store.pending(self.clock(), limit)

    def report_archive_proof(self, task_id: str) -> dict[str, Any]:
        """宿主归档专用私有证据，不是客户端可指定的授权凭证。

        只接受已成功报告，原来源和同意代次在本人锁下再次捕获。返回引用和
        摘要而非原文，供工作区与安全正文同事务追加归档；不申请预算/发起调用。
        """
        self.access.lock()
        run = self.store.get(task_id)
        require(
            run.kind == "report" and run.status == "succeeded" and run.result is not None, "report_not_ready"
        )
        snapshot = self.capture(run)
        return {"sources": [ref.view() for ref in run.sources], "fingerprint": snapshot.fingerprint()}

    def validate_report_archive(self, proof: dict[str, Any]) -> None:
        """逐次验证归档时原来源；不能借当前任务的新版本替换历史授权。

        proof 只来自工作区私有持久快照。关闭再开启同意、来源版本/内容变化、
        删除或停用均因指纹变化而失败；不依赖当前执行结果，亦不恢复旧任务。
        数据库错误直接上抛，避免把临时存储故障误记为永久失效并清掉正文。
        """
        self.access.lock()
        values = proof.get("sources")
        fingerprint = proof.get("fingerprint")
        require(
            isinstance(values, list)
            and 0 < len(values) <= 24
            and isinstance(fingerprint, str)
            and len(fingerprint) == 64
            and all(
                isinstance(item, dict)
                and set(item) == {"kind", "id", "version"}
                and item["kind"] == "message"
                and isinstance(item["id"], str)
                and type(item["version"]) is int
                and item["version"] >= 1
                for item in values
            ),
            "invalid_archive_proof",
            422,
        )
        assert isinstance(values, list)
        refs = tuple(SourceRef(item["kind"], item["id"], item["version"]) for item in values)
        snapshot = self.access.capture("report", refs)
        snapshot.validate_for("report", refs)
        require(snapshot.fingerprint() == fingerprint, "source_or_authorization_changed")

    def retry(
        self, task_id: str, execution_version: int, *, provider_key: str | None = None
    ) -> dict[str, Any]:
        """显式有限重试；未知、已成功、取消和不确定失败均不可重投。

        未配置任务首次接入 provider 时建立来源/同意指纹；已有指纹则永不刷新，
        用户修改来源或撤回后再同意必须新建任务。会议纪要重试复用已有转写。
        """
        self.access.lock()
        run = self.store.get(task_id)
        require(run.version == execution_version, "version_conflict")
        require(run.status in {"blocked", "failed"} and run.retry_allowed, "invalid_transition")
        require(run.attempt < MAX_ATTEMPTS, "attempt_limit")
        if provider_key is not None:
            require(
                isinstance(provider_key, str) and 0 < len(provider_key) <= 128, "invalid_provider_key", 422
            )
            run.provider_key = provider_key
        if run.provider_key is None:
            run.status, run.error_code = "blocked", "external_provider_not_connected"
            return self.save(run)
        snapshot = self.capture(run)
        if run.fingerprint is None:
            self.freeze_admission(run, snapshot)
        # 只有显式重试能从明确失败重新排队。旧许可不能带入新一轮，也不能被再次使用。
        run.status, run.error_code, run.result, run.dispatched = "queued", None, None, False
        return self.save(run)

    def stop(self, run: Run, code: str) -> dict[str, Any]:
        """来源/授权失效后的收口；不把已经取得发送许可解释成供应商已撤销。"""
        usage = (
            self.accounting.interrupt(run.id, run.lease_token, run.dispatched) if self.accounting else None
        )
        run.status = "unknown" if run.dispatched else "cancelled"
        run.error_code, run.retry_allowed = code, False
        if run.dispatched:
            run.usage_state = "review"
        if usage is not None:
            run.usage_state = usage
        if run.kind == "intelligence":
            self.store.drop_baselines(run.id)
        run.result = run.checkpoint = None
        run.lease_token = run.lease_until = None
        return self.save(run)

    def recover(self, run: Run) -> dict[str, Any]:
        """租约到期不再外发；许可前失败可显式重试，许可后只能待核对。"""
        usage = (
            self.accounting.interrupt(run.id, run.lease_token, run.dispatched) if self.accounting else None
        )
        if run.dispatched or usage == "review":
            run.status, run.error_code, run.retry_allowed = "unknown", "execution_result_unknown", False
            run.usage_state = "review"
        else:
            run.status, run.error_code, run.retry_allowed = "failed", "interrupted_before_dispatch", True
        if usage is not None:
            run.usage_state = usage
        run.lease_token = run.lease_until = None
        return self.save(run)

    def prepare(self, task_id: str, available: Callable[[str, str], bool]) -> Work | None:
        """领取独立租约，提交前不允许网络；重复领取 running/终态不会再调用。"""
        self.access.lock()
        run = self.store.get(task_id)
        if run.status == "running":
            if not run.lease_token or run.lease_until is None or self.clock() >= run.lease_until:
                self.recover(run)
            return None
        if run.status != "queued":
            return None
        if run.dispatched:
            # 正常续段及显式重试均已清除许可。矛盾的旧数据不能通过重新领取抹掉
            # 已许可事实，也不能因当前提供方不可用就退回可重试的 blocked。
            self.recover(run)
            return None
        if run.provider_key is None or not available(run.provider_key, run.stage):
            if self.accounting:
                usage = self.accounting.interrupt(run.id, run.lease_token, run.dispatched)
                if usage is not None:
                    run.usage_state = usage
            run.status, run.error_code = "blocked", "external_provider_not_connected"
            self.save(run)
            return None
        require(run.attempt < MAX_ATTEMPTS, "attempt_limit")
        try:
            snapshot = self.capture(run)
            if run.stage == "transcribe":
                require(
                    all(source.duration_ms is not None for source in snapshot.sources),
                    "audio_inspection_required",
                )
        except ExecutionError as exc:
            self.stop(run, exc.code)
            return None
        # 从这次领取起冻结可信时长；后续许可和收尾都只接受完整指纹。
        run.fingerprint = snapshot.fingerprint()
        if run.checkpoint and "pending_audio_indices" in run.checkpoint:
            run.checkpoint = {k: v for k, v in run.checkpoint.items() if k != "pending_audio_indices"} or None
        run.status, run.error_code, run.dispatched = "running", None, False
        run.lease_token = str(uuid4())
        run.lease_until = self.clock() + timedelta(seconds=LEASE_SECONDS)
        work = Work(
            run.id,
            run.lease_token,
            run.stage,
            run.provider_key,
            run.title,
            snapshot,
            deepcopy(run.checkpoint),
            kind=run.kind,
            lease_until=run.lease_until,
        )
        if self.accounting:
            try:
                work = self.accounting.reserve(work)
            except ExecutionError as exc:
                run.status, run.error_code = "blocked", exc.code
                usage = self.accounting.interrupt(run.id, run.lease_token, False)
                if usage is not None:
                    run.usage_state = usage
                run.lease_token = run.lease_until = None
                self.save(run)
                return None
            run.usage_state = "held"
        run.attempt += 1
        self.save(run)
        return work

    def current(self, work: Work) -> Run | None:
        run = self.store.get(work.task_id)
        if run.status != "running" or run.lease_token != work.lease_token or run.stage != work.stage:
            return None
        if not run.lease_token or run.lease_until is None or self.clock() >= run.lease_until:
            self.recover(run)
            return None
        if run.kind == "report" and run.checkpoint is not None:
            # 同一stage跨多章复用，租约之外再核对持久检查点；迟到工作项、错误
            # 游标或变更计划均不能把回执追加到另一章。
            require(run.checkpoint == work.checkpoint, "invalid_checkpoint")
        return run

    def _within_lease(self, run: Run, apply: Callable[[], _Result]) -> _Result | None:
        """领取者持本人锁进入，写完后、释放保存点前再检查原截止时间。

        取得许可或终结时可能等待额度锁，宿主回写也可能跨越截止点。此时不能
        只改执行状态而留下刚写的消费、章节、事件或提醒。先撤销保存点内的全部
        变更，再用外层事务重读原始许可和令牌；不能用 apply 已改写的内存对象
        推断是否外发。外层本人锁未释放，其他领取者只有在整笔提交后才能接管。
        """
        deadline, version = run.lease_until, run.version
        assert deadline is not None  # current 已排除无效租约
        try:
            with self.store.savepoint():
                result = apply()
                if self.clock() >= deadline:
                    raise _LeaseExpired
                return result
        except _LeaseExpired:
            original = self.store.get(run.id)
            require(original.version == version and original.status == "running", "version_conflict")
            self.recover(original)
            return None

    def authorize(self, work: Work) -> bool:
        """发送前再验来源/同意并持久化许可；网络必须在这个事务提交后发生。

        无法原子化本地提交和远端接受，提交后强杀按未知收口。重复 authorize
        返回 False，防止同一 Work 被调用两次；不能把许可当可重复使用的令牌。
        """
        self.access.lock()
        run = self.current(work)
        if run is None or run.dispatched:
            return False
        return self._within_lease(run, lambda: self._authorize(run, work)) is True

    def _authorize(self, run: Run, work: Work) -> bool:
        try:
            self.capture(run)
            if self.accounting:
                self.accounting.authorize(work)
        except ExecutionError as exc:
            if run.kind == "report" and run.checkpoint is not None and exc.code == "task_quota_day_changed":
                # UTC换日只使旧日发送许可失效，不表示来源撤回。此处尚未外发，
                # 释放剩余预留并保留已付章节；只能本人显式重试后重新预留当日池，
                # 不自动跨日续费，也不重发已完成章。若当前来源失效，capture已先
                # 抛出不同原因，仍走下面不可恢复的停止/清理路径。
                if self.accounting:
                    usage = self.accounting.interrupt(run.id, run.lease_token, False)
                    if usage is not None:
                        run.usage_state = usage
                run.status, run.error_code, run.retry_allowed = "blocked", exc.code, True
                run.lease_token = run.lease_until = None
                self.save(run)
            else:
                self.stop(run, exc.code)
            return False
        run.dispatched, run.usage_state = True, "review"
        self.save(run)
        return True

    def finalize(
        self,
        work: Work,
        outcome: Outcome | None = None,
        *,
        error: str | None = None,
        usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """独立终结事务；旧租约结果无效，发布失败回滚且不得重新调用 provider。

        错误仅接受本地分类。任意网络/厂商异常保守 unknown，明确未执行可重试；
        已返回但结构不合法是失败并保留待核对，不能借失败重投重复收费。
        """
        self.access.lock()
        run = self.current(work)
        if run is None:
            return self.get(work.task_id)
        # 先校验结果与许可，再进入账务端口。无许可时仅本地请求构造失败可收口；
        # 迟到的旧令牌已在 current 被拦截，不能释放新一轮的预留。
        require(run.dispatched or (outcome is None and error == "invalid_request"), "dispatch_not_authorized")
        result = self._within_lease(run, lambda: self._finalize(run, work, outcome, error, usage))
        return self.get(work.task_id) if result is None else result

    def _finalize(
        self,
        run: Run,
        work: Work,
        outcome: Outcome | None,
        error: str | None,
        usage: dict[str, Any] | None,
    ) -> dict[str, Any]:
        # 先收费用事实，再验证正文来源；来源删除不等于服务未执行。所有更新仍在
        # 同一事务，成果写回或账务失败均整体回滚，不以网络重发修补数据库失败。
        accounting_state = None
        if self.accounting:
            accounting_state = self.accounting.finish(work, outcome.usage if outcome else usage, error)
            if accounting_state == "review":
                run.status, run.error_code, run.retry_allowed = "unknown", "usage_review_required", False
                run.usage_state = "review"
                run.result = None
                # 未知当前章不能重发；已完成章节私有保留供故障核对，既不公开为
                # 完整报告，也不借运营结案恢复执行。删源/注销/结案仍清全部正文。
                if run.kind != "report":
                    run.checkpoint = None
                run.lease_token = run.lease_until = None
                return self.save(run)
        try:
            snapshot = self.capture(run)
        except ExecutionError as exc:
            return self.stop(run, exc.code)
        if outcome is None:
            require(
                error in {"rejected", "invalid_result", "invalid_request", "unknown"},
                "invalid_finalization",
                422,
            )
            if error == "rejected" or (error == "invalid_request" and not run.dispatched):
                run.status, run.error_code, run.retry_allowed = (
                    "failed",
                    "provider_rejected_before_execution",
                    True,
                )
                run.usage_state = "not_sent" if run.checkpoint is None else run.usage_state
            elif error == "invalid_result":
                run.status, run.error_code, run.retry_allowed = "failed", "invalid_provider_result", False
                run.usage_state = "review"
            else:
                run.status, run.error_code, run.retry_allowed = "unknown", "execution_result_unknown", False
                run.usage_state = "review"
        else:
            payload = deepcopy(outcome.payload)
            sources = [source.metadata(f"s{i}") for i, source in enumerate(snapshot.sources, 1)]
            generated_at = self.clock().isoformat()
            if run.kind == "report" and run.checkpoint is not None:
                next_checkpoint = report.append(run.checkpoint, payload, outcome.usage)
                total = len(next_checkpoint["plan"])
                completed = len(next_checkpoint["sections"])
                if completed < total:
                    run.checkpoint, run.status, run.attempt = next_checkpoint, "queued", 0
                else:
                    run.result = {
                        "schema": "report.v1",
                        "title": run.title,
                        "sections": next_checkpoint["sections"],
                        "sources": sources,
                        "generated_at": generated_at,
                        "usage": next_checkpoint["usage"],
                        "report_generation": {"completed": completed, "total": total},
                    }
                    run.checkpoint, run.status = None, "succeeded"
            elif run.stage == "transcribe" and run.kind == "meeting":
                # 每次许可只覆盖 audio_index 指定的一份原音。将本次已验证的全局
                # 时间片段追加到原检查点，成功提交后才能领取下一段；数据库提交
                # 失败沿原租约恢复为未知，绝不以重新转写修复保存错误。
                previous = run.checkpoint or {}
                segments = deepcopy(previous.get("segments", [])) + payload["segments"]
                for index, segment in enumerate(segments, 1):
                    segment["segment_id"] = f"t{index}"
                old_usage = previous.get("usage", {"audio_ms": 0})["audio_ms"]
                observed = outcome.usage["audio_ms"]
                total_usage = None if old_usage is None or observed is None else old_usage + observed
                completed = work.audio_index + 1
                run.checkpoint = {
                    "segments": segments,
                    "sources": sources,
                    "transcribed_at": generated_at,
                    "usage": {"audio_ms": total_usage},
                    "completed_sources": completed,
                }
                run.status, run.stage = (
                    "queued",
                    "minutes" if completed == len(snapshot.sources) else "transcribe",
                )
                # 每段与纪要各自有限尝试；成功段不再重发，纪要失败不重新转写。
                run.attempt = 0
            else:
                if run.kind == "voice":
                    # 仅返回可供用户编辑的转写，不建Conversation/Message、不发Chat，
                    # 不自动入记忆。时间戳保留原ASR定位；可信时长来自冻结的来源。
                    payload["text"] = "\n".join(segment["content"] for segment in payload["segments"])
                    payload["duration_ms"] = snapshot.sources[0].duration_ms
                if run.kind == "intelligence":
                    from .intelligence import event_signature, judge

                    if snapshot.change_rule == "baseline-v1":
                        from .baseline_flow import judge as baseline_judge

                        payload = baseline_judge(
                            snapshot,
                            payload,
                            run,
                            self.store,
                            self.verify_baseline,
                            usage_known=bool(outcome.usage)
                            and all(v is not None for v in outcome.usage.values()),
                        )
                    elif snapshot.change_rule == "evidence-v1":
                        payload = judge(snapshot, payload)
                    elif snapshot.intelligence_context:
                        payload["judgment"] = {
                            "rule_version": "legacy",
                            "considered": len(payload["items"]),
                            "accepted": len(payload["items"]),
                            "suppressed": {},
                            "context_sources": [
                                item.metadata(f"c{i}")
                                for i, item in enumerate(snapshot.intelligence_context, 1)
                            ],
                        }
                    candidate_count = len(payload["items"])
                    payload["items"] = [
                        item
                        for item in payload["items"]
                        if self.store.remember_event(
                            run.dedupe_scope,
                            event_signature(snapshot, item)
                            if snapshot.change_rule == "evidence-v1"
                            else digest(" ".join(item["event_key"].casefold().split())),
                            run.id,
                        )
                    ]
                    payload["no_update"] = not payload["items"]
                    if "judgment" in payload:
                        judgment = payload["judgment"]
                        judgment["accepted"] = len(payload["items"])
                        duplicate_count = candidate_count - len(payload["items"])
                        if duplicate_count:
                            judgment["suppressed"]["duplicate_evidence"] = duplicate_count
                run.result = {
                    "schema": f"{run.kind}.v1",
                    "title": run.title,
                    **payload,
                    "sources": sources,
                    "generated_at": generated_at,
                    "usage": deepcopy(outcome.usage),
                }
                if run.kind == "meeting":
                    assert run.checkpoint is not None
                    run.result["transcript"] = deepcopy(run.checkpoint)
                    run.result["usage"] = {
                        "asr": deepcopy(run.checkpoint["usage"]),
                        "chat": deepcopy(outcome.usage),
                    }
                    run.checkpoint = None
                run.status = "succeeded"
            run.error_code = None
            run.usage_state = "observed" if all(v is not None for v in outcome.usage.values()) else "review"
            if run.kind == "meeting" and run.result is not None:
                if any(v is None for v in run.result["usage"]["asr"].values()):
                    run.usage_state = "review"
            # 已完成阶段不再持发送许可，下一阶段重新 prepare/authorize。
            run.dispatched = False
        run.lease_token = run.lease_until = None
        if accounting_state is not None:
            run.usage_state = accounting_state
        return self.save(run)

    def cancel(self, task_id: str, execution_version: int) -> dict[str, Any]:
        """本地取消不等于远端已停止；外发后转 unknown，普通重试始终禁止。"""
        self.access.lock()
        run = self.store.get(task_id)
        require(run.version == execution_version, "version_conflict")
        require(run.status in {"blocked", "queued", "running"}, "invalid_transition")
        return self.stop(run, "cancelled_after_dispatch" if run.dispatched else "cancelled")

    def purge(self, task_id: str) -> dict[str, Any]:
        """供宿主源删除/注销流程调用，清正文和转写并隔离迟到结果。

        保留最小幂等 tombstone 和事件键，避免旧队列或旧请求重新生成已删除内容；
        事件键为摘要，没有事件正文。备份恢复仍需宿主重放删除事实。
        """
        self.access.lock()
        run = self.store.get(task_id)
        return self.stop(run, "source_deleted")

    def cleanup_sources(self, task_id: str) -> tuple[SourceRef, ...]:
        """受信宿主删除用的不可变引用端口，不允许跨模块读取私有仓储。

        权属仍由执行仓储限定；只返回本任务原有引用，不接受客户端替换来源。
        清理应在撤回同意后仍能完成，所以不调用用于读取正文的 capture；调用
        方必须在同事务先执行 purge，再登记原音删除。这里不提交、不读文件。
        """
        self.access.lock()
        return self.store.get(task_id).sources

    def close_usage(self, task_id: str, state: str) -> dict[str, Any]:
        """运营结案只收口计量，不恢复正文/checkpoint、不重新排队或授予重试。

        注销后的宿主已去标识化，允许仅更新最小执行事实；不能为结账重建页面正文。
        """
        self.access.lock()
        run = self.store.get(task_id)
        require(state in {"review", "settled", "released"}, "invalid_usage_state", 422)
        # 运营回执只可收口待核对任务。旧回执不得清空新租约、已发布成果或反转
        # 已经结清的费用；冲突必须让调用者回滚同事务账务写入。
        require(run.status == "unknown" and run.usage_state == "review", "invalid_transition")
        run.usage_state, run.retry_allowed = state, False
        run.result = run.checkpoint = None
        run.lease_token = run.lease_until = None
        if run.status == "unknown" and state != "review":
            run.status, run.error_code = "failed", "usage_reconciled_no_result"
        if state != "review":
            run.dispatched = False
        if not run.title:
            previous = run.version
            run.version += 1
            self.store.save(run, previous)
            return self.view(run)
        return self.save(run)
