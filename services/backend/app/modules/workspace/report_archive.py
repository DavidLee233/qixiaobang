"""报告历史归档用例：显式追加、安全快照、原授权守卫与失效清理。

复用既有强制RLS的Revision表，独立ReportArchive种类不能被通用审计接口枚举。
version是归档时Task宿主版本，可能不连续；同版本只追加一次，不覆盖、不改成
最新正文、不重生成。事务由HTTP/维护入口拥有；所有写先取得本人作用域锁。
"""

import hmac
from typing import Any

from app.modules.task_execution.public import ExecutionError
from .domain import WorkspaceError, require
from .meeting_sharing import document_digest
from .task_flow import TaskFlow


class ReportArchives:
    def __init__(self, flow: TaskFlow):
        self.flow, self.ws = flow, flow.workspace

    def report(self, identifier: str) -> dict[str, Any]:
        """报告本人/企业权属来自仓储，不接受归档载荷自行声称的所有者。"""
        self.flow.access.lock()
        row = self.ws.store.get("Task", identifier)
        require(row["kind"] == "report" and row["status"] != "deleted", 404, "not_found", "报告不存在")
        return row

    def _preview(self, row: dict[str, Any]) -> dict[str, Any]:
        """只返回归档时白名单正文；证据、定位、审计字段从不交付给HTTP。

        与当前宿主版本解耦，但宿主删除/账号与同意/原来源失效仍须阻断。
        墓碑不复活，存储正文损坏或摘要不符也不能回退到当前任务缓存。
        """
        self.report(row["resource_id"])
        data = row["data"]
        require(
            row["status"] == "active"
            and data.get("schema") == "report-archive.v1"
            and isinstance(data.get("proof"), dict)
            and isinstance(data.get("document"), dict)
            and isinstance(data.get("digest"), str),
            410,
            "report_archive_unavailable",
            "历史版本已失效",
        )
        self.flow.execution.validate_report_archive(data["proof"])
        document = data["document"]
        require(
            document.get("report_version") == row["version"]
            and hmac.compare_digest(document_digest(document), data["digest"]),
            410,
            "report_archive_unavailable",
            "历史版本已失效",
        )
        return {"version": row["version"], "digest": data["digest"], "document": document}

    def preview(self, identifier: str, version: int) -> dict[str, Any]:
        """确切选择；未归档版本不自动创建、不返回最新版本、不读取通用审计。"""
        self.report(identifier)
        row = self.ws.store.report_archive(identifier, version)
        require(row is not None, 404, "not_found", "尚未归档该版本")
        assert row is not None
        return self._preview(row)

    def create(self, identifier: str, version: int, digest: str, confirmed: bool) -> dict[str, Any]:
        """已审阅成果同事务追加；丢回执后相同确认幂等且无需新的模型调用。

        已归档的旧版本可安全重读而不要求当前宿主仍等于旧版本；来源失效、
        摘要变化和墓碑仍拒绝。不能由客户端上传正文/来源证明或覆盖已有版本。
        """
        self.ws.writable()
        require(confirmed is True, 422, "confirmation_required", "请审阅并确认归档当前报告")
        self.report(identifier)
        existing = self.ws.store.report_archive(identifier, version)
        if existing is not None:
            preview = self._preview(existing)
        else:
            from .report_sharing import project_report

            preview = project_report(self.flow, identifier, version)
        require(
            hmac.compare_digest(preview["digest"], digest),
            409,
            "report_preview_changed",
            "报告与预览不一致，请刷新后重新确认",
        )
        if existing is None:
            proof = self.flow.execution.report_archive_proof(identifier)
            self.ws.store.add(
                "Revision",
                {
                    "schema": "report-archive.v1",
                    "document": preview["document"],
                    "digest": digest,
                    "proof": proof,
                },
                resource_type="ReportArchive",
                resource_id=identifier,
                version=version,
            )
        return preview

    def list(self, identifier: str, page: int, page_size: int) -> dict[str, Any]:
        """有界历史摘要列表，失效版本仅保留编号/时间供本人辨识。

        原文不进列表；只捕获业务失效，数据库/编程异常继续上抛。读取不隐式
        归档或清理；需读正文时再复核，不能把列表available当成后续授权凭证。
        """
        require(
            type(page) is int and page >= 1 and type(page_size) is int and 1 <= page_size <= 100,
            422,
            "invalid_page",
            "分页参数无效",
        )
        self.report(identifier)
        rows, total = self.ws.store.report_archives(identifier, (page - 1) * page_size, page_size)
        items = []
        for row in rows:
            value: dict[str, Any] = {
                "version": row["version"],
                "digest": "",
                "title": "",
                "generated_at": "",
                "archived_at": row["created_at"].isoformat(),
                "available": False,
            }
            try:
                preview = self._preview(row)
            except (WorkspaceError, ExecutionError):
                pass
            else:
                value.update(
                    digest=preview["digest"],
                    title=preview["document"]["title"],
                    generated_at=preview["document"]["generated_at"],
                    available=True,
                )
            items.append(value)
        return {"items": items, "page": page, "page_size": page_size, "total": total}

    def clean(self, *, all_records: bool = False) -> int:
        """维护的失效副本清理；每批100条，不改原版本号或其它类型历史。

        每次匿名/本人读取已即时阻断；此维护仅清除冗余正文和原引用。撤回可
        all_records同事务立即清理；普通补扫只处理确定业务失效，数据库错误
        整体回滚，不能误删历史。相关分享同时清正文且保留撤销事实。
        """
        self.flow.access.lock()
        offset, cleaned = 0, 0
        while True:
            rows, _ = self.ws.store.report_archives(None, offset, 100)
            for row in rows:
                if row["status"] != "active":
                    continue
                invalid = all_records
                if not invalid:
                    try:
                        self._preview(row)
                    except (WorkspaceError, ExecutionError):
                        invalid = True
                if invalid:
                    self.ws.store.redact_report_archive(row["id"])
                    # 撤回会先将链接标为revoked；清理必须覆盖这些已失效副本，
                    # 不能只扫active而永久留下撤回前的经营正文。保留原撤销事实。
                    for share in self.ws.store.rows("Share"):
                        data = share["data"]
                        if (
                            data.get("source_kind") == "report"
                            and data.get("archived") is True
                            and data.get("task_id") == row["resource_id"]
                            and data.get("task_version") == row["version"]
                            and bool(data.get("document"))
                        ):
                            self.ws.store.change(
                                "Share",
                                share["id"],
                                share["version"],
                                {**data, "document": {}},
                                "source_deleted" if share["status"] == "active" else share["status"],
                            )
                    cleaned += 1
            if len(rows) < 100:
                return cleaned
            offset += 100
