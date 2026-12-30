"""报告交付用例：本人所选有效版本、最小公开投影和逐次来源复核。

版本指所选宿主报告的乐观锁版本；归档模式显式选择同号历史快照。公开内容
只来自本人确认的章节与安全引用编号；原材料全文、内部定位、费用及模型配置
不在交付包中。正文自身可能含经营信息，发布前必须由本人审阅，不能声称自动脱敏。
所有读写复用请求事务及本人作用域锁；不调用提供方，不产生任何费用或任务。
"""

from datetime import timedelta
import hashlib
import hmac
import json
import re
import secrets
from typing import Any, cast

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.task_execution.public import ExecutionError
from .domain import WorkspaceError, instant, now, require
from .meeting_sharing import MAX_DOCUMENT_BYTES, document_digest
from .task_flow import TaskFlow


def project_report(flow: TaskFlow, identifier: str, version: int) -> dict[str, Any]:
    """持本人锁读取确切版本，再通过执行公开门面重新验证身份、同意和来源。

    不从 Task 缓存直接公开结果。来源标题、UUID、位置及 URL 均不复制；只留下
    报告内 s1 等编号、固定类别名、生成时版本和观察时间，供读者核对引用关系。
    结构异常或体积超界明确拒绝，不截断用户所见内容，也不回退旧缓存。
    """
    ws = flow.workspace
    ws.store.lock()
    row = ws.store.get("Task", identifier)
    require(row["kind"] == "report" and row["status"] != "deleted", 404, "not_found", "报告不存在")
    require(row["version"] == version, 409, "report_preview_changed", "报告已变化，请重新打开详情")
    require("execution_version" in row["data"], 409, "report_not_ready", "报告尚无可交付成果")
    row = flow.visible(row)
    result = row["data"].get("result")
    require(
        row["status"] == "succeeded" and isinstance(result, dict),
        409,
        "report_not_ready",
        "报告未完成或来源已失效",
    )
    assert isinstance(result, dict)
    sections, sources = result.get("sections"), result.get("sources")
    require(
        isinstance(sections, list)
        and 0 < len(sections) <= 16
        and isinstance(sources, list)
        and 0 < len(sources) <= 24,
        422,
        "invalid_report_document",
        "报告结构不完整或过大",
    )
    assert isinstance(sections, list) and isinstance(sources, list)
    allowed: set[str] = set()
    references = []
    for item in sources:
        require(
            isinstance(item, dict)
            and isinstance(item.get("source_id"), str)
            and bool(re.fullmatch(r"s[1-9][0-9]{0,4}", item["source_id"]))
            and item["source_id"] not in allowed
            and type(item.get("version")) is int
            and item["version"] >= 1
            and isinstance(item.get("observed_at"), str),
            422,
            "invalid_report_document",
            "报告来源版本不完整",
        )
        allowed.add(item["source_id"])
        references.append(
            {
                "source_id": item["source_id"],
                "label": "本人选定的依据",
                "version": item["version"],
                "observed_at": item["observed_at"],
            }
        )
    require(
        all(
            isinstance(item, dict)
            and isinstance(item.get("heading"), str)
            and bool(item["heading"].strip())
            and isinstance(item.get("body"), str)
            and bool(item["body"].strip())
            and isinstance(item.get("source_ids"), list)
            and bool(item["source_ids"])
            and all(isinstance(ref, str) and ref in allowed for ref in item["source_ids"])
            and len(set(item["source_ids"])) == len(item["source_ids"])
            for item in sections
        )
        and isinstance(row["data"].get("title"), str)
        and isinstance(result.get("generated_at"), str),
        422,
        "invalid_report_document",
        "报告章节或引用不完整",
    )
    document = {
        "title": row["data"]["title"],
        "report_version": version,
        "generated_at": result["generated_at"],
        "sections": [{key: item[key] for key in ("heading", "body", "source_ids")} for item in sections],
        "sources": references,
    }
    require(
        len(json.dumps(document, ensure_ascii=False).encode("utf-8")) <= MAX_DOCUMENT_BYTES,
        422,
        "report_document_too_large",
        "报告内容过大，暂不能交付",
    )
    return {"version": version, "digest": document_digest(document), "document": document}


class ReportSharing:
    def __init__(self, flow: TaskFlow):
        self.flow, self.ws = flow, flow.workspace

    def preview(self, identifier: str, version: int, archived: bool = False) -> dict[str, Any]:
        if archived:
            from .report_archive import ReportArchives

            return ReportArchives(self.flow).preview(identifier, version)
        return project_report(self.flow, identifier, version)

    def create(
        self,
        identifier: str,
        version: int,
        digest: str,
        expires_at: str,
        confirmed: bool,
        archived: bool = False,
    ) -> dict[str, Any]:
        """同事务核对所见版本/摘要并保存快照；失败回滚，丢回执不能自动重发。

        令牌只在创建响应返回一次，数据库只保存摘要。单份链接有独立撤销状态，
        最长30天；管理员身份不允许代他人发布。复用既有分享管理/撤销，不建新账本。
        """
        self.ws.writable()
        require(confirmed is True, 422, "confirmation_required", "请确认公开这份报告")
        expires, current = instant(expires_at), now()
        require(
            current < expires <= current + timedelta(days=30),
            422,
            "invalid_expiration",
            "有效期须在未来30天以内",
        )
        preview = self.preview(identifier, version, archived)
        require(
            hmac.compare_digest(preview["digest"], digest),
            409,
            "report_preview_changed",
            "报告已变化，请重新预览并确认",
        )
        token = secrets.token_urlsafe(32)
        row = self.ws.store.add(
            "Share",
            {
                "source_kind": "report",
                "task_id": identifier,
                "task_version": version,
                "digest": digest,
                "document": preview["document"],
                "expires_at": expires.isoformat(),
                **({"archived": True} if archived else {}),
            },
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
        )
        return {**row, "token": token, "public_path": f"/api/v1/public/report-shares/{token}"}


def report_capability(session: Session, token: str) -> dict[str, str] | None:
    """匿名只可定位确切报告分享；无通用 RLS 豁免或 SQLite 私表回退。

    受限函数固定 search_path，仅 qxb_runtime 有 EXECUTE；事务局部能力摘要
    必须匹配实参，返回的本人/企业定位仅供受信应用使用，不返回 HTTP 调用方。
    """
    require(
        session.get_bind().dialect.name == "postgresql",
        501,
        "public_share_unconfigured",
        "匿名报告分享尚未完成部署",
    )
    digest = hashlib.sha256(token.encode()).hexdigest()
    session.execute(text("SELECT set_config('qxb.share',:digest,true)"), {"digest": digest})
    installed = session.scalar(
        text("SELECT to_regprocedure('public.qxb_report_share_capability(text)') IS NOT NULL")
    )
    require(bool(installed), 501, "public_share_unconfigured", "匿名报告分享尚未完成部署")
    return cast(
        dict[str, str] | None,
        session.scalar(text("SELECT public.qxb_report_share_capability(:digest)"), {"digest": digest}),
    )


def read_public_report(session: Session, token: str) -> dict[str, Any]:
    """初次定位后取得本人锁重读，再重验报告/全部来源；防止并发撤销旧行竞态。

    账户停用、同意撤回、来源变化、报告版本变化或令牌到期均返回410且不含正文。
    数据库故障不伪装失效。每次读取只返回安全投影，不授权原消息、文件或私有接口。
    """
    require(bool(re.fullmatch(r"[A-Za-z0-9_-]{20,100}", token)), 404, "not_found", "分享不存在")
    capability = report_capability(session, token)
    require(capability is not None, 410, "share_unavailable", "分享已失效")
    assert capability is not None
    from app.operations import context

    actor = Principal(capability["owner_id"], capability["tenant_id"], "member")
    ws = context(session, actor)
    ws.store.lock()
    try:
        row = ws.store.get("Share", capability["id"])
        data = row["data"]
        require(
            hmac.compare_digest(row["token_hash"], hashlib.sha256(token.encode()).hexdigest())
            and row["status"] == "active"
            and data.get("source_kind") == "report"
            and instant(data["expires_at"]) > now(),
            410,
            "share_unavailable",
            "分享已失效",
        )
        # 缺省仍走旧当前版本守卫，旧链接不会因部署而自动转成永久历史快照。
        # 只有明确发布的归档链接读取不可变版本，并重验归档时原来源和授权。
        require(type(data.get("archived", False)) is bool, 410, "share_unavailable", "分享已失效")
        preview = ReportSharing(TaskFlow(session, actor, ws)).preview(
            data["task_id"], data["task_version"], data.get("archived", False)
        )
        require(
            preview["digest"] == data["digest"] and document_digest(data["document"]) == data["digest"],
            410,
            "share_unavailable",
            "分享已失效",
        )
        return {"document": preview["document"], "expires_at": data["expires_at"]}
    except (WorkspaceError, ExecutionError):
        raise WorkspaceError(410, "share_unavailable", "分享已失效") from None
