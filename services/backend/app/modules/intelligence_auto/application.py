"""定时选材用例：纯编排、显式状态和幂等，不调用搜索/网页/模型或提交事务。

所有入口先锁workspace本人scope，再访问本模块意图；调度者重复派发仍由同一
持久next_run_at和slot唯一键判重。配置版本只在本人保存时递增，调度更新时间
不改变授权代次。外部步骤由worker在短事务之间调用，终结与宿主任务同事务。
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4
from app.modules.task_execution.domain import SourceRef
from .domain import AutoError, Evidence, Scan, Schedule, aware, now, public_queries, require
from .ports import Access, Store


class Service:
    def __init__(self, store: Store, access: Access, clock: Callable[[], datetime] = now):
        self.store, self.access, self.clock = store, access, clock

    def configure(
        self, *, version: int, enabled: bool, interval_hours: int, queries: object, confirmed: bool
    ) -> Schedule:
        """每次启用保存均需独立公开检索确认；关闭不需要确认或有效活动方向。

        同意恢复/总开关重开/查询修改后，旧意图与网页来源不能借新授权复活。
        保存只创建本地周期意图，不能隐式联网；首次到期为保存时刻。
        """
        self.access.lock()
        self.access.editable()
        current = self.store.schedule()
        require(type(version) is int and version == current.version, "version_conflict")
        require(type(enabled) is bool and type(confirmed) is bool, "invalid_settings", 422)
        require(type(interval_hours) is int and 1 <= interval_hours <= 168, "invalid_interval", 422)
        values = public_queries(queries, enabled=enabled)
        require(not enabled or confirmed, "confirmation_required", 422)
        stamp = self.access.scope() if enabled else ""
        value = Schedule(
            current.version + 1, enabled, interval_hours, values, stamp, self.clock() if enabled else None
        )
        self.store.save_schedule(value, current.version)
        return value

    def issue(self, config_stamp: str, daily_scans: int) -> str | None:
        """只生成当前到期的一份意图，不追赶过去时段；每日上限按本人UTC日计。

        上限保守计入已创建且未实际出站的意图，避免通过取消或异常反复刷额度。
        供应商请求额度是独立技术护栏，不冒充货币或已核实的供应商账单。
        """
        self.access.lock()
        schedule, at = self.store.schedule(), self.clock()
        if (
            not schedule.enabled
            or schedule.attention
            or schedule.next_run_at is None
            or aware(schedule.next_run_at) > at
        ):
            return None
        require(schedule.authorization_stamp == self.access.scope(), "authorization_changed")
        require(1 <= daily_scans <= 24 and bool(config_stamp), "deployment_not_ready")
        if self.store.count_day(at) >= daily_scans:
            schedule.next_run_at = at.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            self.store.save_schedule(schedule, schedule.version)
            return None
        slot = f"{schedule.version}:{aware(schedule.next_run_at).isoformat()}"
        # scope已由仓储双权属限定；不同所有者即使同一slot也使用随机UUID命名空间。
        identifier = str(uuid4())
        row = Scan(
            identifier,
            schedule.version,
            slot,
            schedule.authorization_stamp,
            config_stamp,
            schedule.queries,
            at - timedelta(hours=schedule.interval_hours),
            at,
            at,
        )
        self.store.add_scan(row)
        schedule.next_run_at = at + timedelta(hours=schedule.interval_hours)
        self.store.save_schedule(schedule, schedule.version)
        return identifier

    def validate(self, row: Scan, config_stamp: str) -> None:
        """每次搜索/网页读取及最终保存前复核，失败不会继续下一个外部步骤。"""
        current = self.store.schedule()
        require(
            current.enabled and not current.attention and current.version == row.schedule_version,
            "schedule_changed",
        )
        require(
            current.authorization_stamp == row.authorization_stamp == self.access.scope(),
            "authorization_changed",
        )
        require(bool(config_stamp) and config_stamp == row.config_stamp, "configuration_changed")

    def save(self, row: Scan) -> None:
        expected = row.version
        row.version += 1
        self.store.save_scan(row, expected)

    def claim(self, identifier: str, config_stamp: str) -> Scan | None:
        self.access.lock()
        row, at = self.store.scan(identifier), self.clock()
        if row.status not in {"queued", "running"}:
            return None
        if row.status == "running":
            if row.lease_until is not None and aware(row.lease_until) > at:
                return None
            if row.dispatched:
                # 许可与真正发送之间中断也保守视为未知，不能把“没记录结果”当未收费。
                self.stop(row, "unknown", "collection_outcome_unknown")
                return None
        self.validate(row, config_stamp)
        row.status, row.lease_token = "running", str(uuid4())
        row.lease_until = at + timedelta(seconds=120)
        self.save(row)
        return row

    def running(self, identifier: str, token: str, config_stamp: str) -> Scan:
        self.access.lock()
        row = self.store.scan(identifier)
        require(
            row.status == "running"
            and row.lease_token == token
            and row.lease_until is not None
            and aware(row.lease_until) > self.clock(),
            "lease_lost",
        )
        self.validate(row, config_stamp)
        return row

    def permit(self, identifier: str, token: str, config_stamp: str, kind: str) -> None:
        """在每次实际出站前提交许可和有界请求计数，不将Key/URL放入持久记录。

        最多三次搜索加三次网页；worker不自动重试任何请求。进程崩溃后已许可
        记录转unknown并暂停后续周期，需用户在核对后明确另存新的授权意图。
        """
        row = self.running(identifier, token, config_stamp)
        require(kind in {"search", "web"} and row.requests < 6, "request_limit")
        row.requests += 1
        row.dispatched = True
        row.lease_until = self.clock() + timedelta(seconds=120)
        self.save(row)

    def finish(self, identifier: str, token: str, config_stamp: str, evidence: tuple[Evidence, ...]) -> Scan:
        """有界公开证据与唯一宿主任务同事务；空来源不伪装无变化或模型成功。

        模型任务继续经过原来源重验/预算/独立路由和通知去重。数据库或宿主写入
        失败整体回滚；worker不得靠再次搜索补救不确定的提交结果。
        """
        row = self.running(identifier, token, config_stamp)
        require(
            len(evidence) <= 3 and all(item.scan_id == row.id for item in evidence), "invalid_evidence", 422
        )
        if not evidence:
            self.stop(row, "empty", "no_sources")
            return row
        require(sum(len(item.content.encode("utf-8")) for item in evidence) <= 18000, "invalid_evidence", 422)
        for item in evidence:
            self.store.add_evidence(item)
        row.status, row.source_count = "enqueued", len(evidence)
        row.lease_token, row.lease_until = None, None
        self.save(row)
        row.task_id = self.access.enqueue(
            "定时公开情报扫描",
            f"auto-intelligence:{row.id}",
            tuple(SourceRef("web", item.id, 1) for item in evidence),
        )
        self.save(row)
        return row

    def stop(self, row: Scan, status: str, reason: str) -> None:
        """停止只收口本次许可事实；未知采集暂停同配置，不重发已许可步骤。"""
        require(status in {"empty", "blocked", "failed", "unknown", "cancelled"}, "invalid_status", 422)
        row.status, row.reason = status, reason
        row.lease_token, row.lease_until = None, None
        self.save(row)
        if status == "unknown":
            schedule = self.store.schedule()
            if schedule.version == row.schedule_version:
                schedule.attention = "collection_outcome_unknown"
                self.store.save_schedule(schedule, schedule.version)

    def source(self, ref: SourceRef) -> Evidence:
        """只读本人已交任务的采集证据；来源1固定，配置/同意/主题变化立即失效。"""
        self.access.lock()
        require(ref.kind == "web" and ref.version == 1, "invalid_source", 422)
        evidence = self.store.evidence(ref.id)
        row = self.store.scan(evidence.scan_id)
        current = self.store.schedule()
        require(
            row.status == "enqueued" and current.enabled and current.version == row.schedule_version,
            "source_or_authorization_changed",
        )
        require(
            current.authorization_stamp == row.authorization_stamp == self.access.scope(),
            "authorization_changed",
        )
        require(bool(evidence.content and evidence.url), "source_deleted")
        return evidence

    def list_runs(self, page: int, size: int) -> dict[str, Any]:
        self.access.lock()
        current = self.store.schedule()
        try:
            authorized = current.enabled and current.authorization_stamp == self.access.scope()
        except AutoError:
            # 撤回、停用和主题变动只隐藏旧任务引用；数据库故障仍向外传播。
            authorized = False
        rows, total = self.store.runs(page, size)
        result = []
        for row in rows:
            view = row.view()
            # 已改变配置的历史只显示最少记录，不能继续提供旧任务跳转和来源数。
            if row.schedule_version != current.version or not authorized:
                view.update(task_id=None, source_count=0)
            result.append(view)
        return {"items": result, "total": total, "page": page, "page_size": size}
