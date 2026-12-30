"""决策外部资料的部署能力。文件仅加载到 Worker 的进程内存。

普通对话与平台管理员的模型诊断开关都不能授权这些能力。公开能力只返回
开关及可选接收方代号和确认摘要，不返回域名、凭据位置或供应商账户信息。
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session
from app.modules.evidence_admin.public import Route, published, deployment_stamp
from app.providers.adapters.evidence_http import safe_host
from app.providers.common import ErrorCode, ProviderError
from .policy import load_policy


def _hosts(name: str) -> tuple[str, ...]:
    hosts = tuple(dict.fromkeys(x.strip().lower() for x in os.getenv(name, "").split(",") if x.strip()))
    return hosts if len(hosts) <= 20 and all(map(safe_host, hosts)) else ()


def _exists(path: str) -> bool:
    try:
        return bool(path and Path(path).is_file())
    except (OSError, ValueError):
        return False


def read_key(path: str) -> str:
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(4097)
        value = raw.strip()
        if len(raw) <= 4096 and value and all(33 <= c <= 126 for c in value):
            return value.decode("ascii")
    except (OSError, ValueError):
        pass
    raise ProviderError(ErrorCode.NOT_CONFIGURED)


@dataclass(frozen=True)
class SourceConfig:
    bocha_path: str = field(repr=False)
    mineru_path: str = field(repr=False)
    web_hosts: tuple[str, ...]
    upload_hosts: tuple[str, ...]
    result_hosts: tuple[str, ...]
    daily_runs: int
    search: Route = Route()
    web: Route = Route()
    document: Route = Route()

    def run_limit(self, sources: dict[str, Any]) -> int:
        """沿用平台 UTC 日共享计数，按本次选中能力取更小的门槛，不另开配额池。"""
        return min(
            self.daily_runs,
            self.search.runs if sources.get("public_query") else 1000,
            self.web.runs if sources.get("read_web") else 1000,
            self.document.runs if sources.get("document_id") else 1000,
        )

    def stamp(self, sources: dict[str, Any]) -> dict[str, str]:
        """未选择的能力变更不阻断当前请求。旧队列缺少摘要时重新发起才可出站。"""
        result = {}
        if sources.get("public_query"):
            result["search"] = deployment_stamp(self.search, self.bocha_path, (), self.daily_runs)
        if sources.get("read_web"):
            result["web"] = deployment_stamp(self.web, "", self.web_hosts, self.daily_runs)
        if sources.get("document_id"):
            result["document"] = deployment_stamp(
                self.document,
                self.mineru_path,
                (*self.upload_hosts, "|", *self.result_hosts),
                self.daily_runs,
            )
        return result

    def recipient(self, route: Route) -> dict[str, str] | None:
        """扩展端点必须新确认；内置沿用原来的明确告知。输出不包含接入地址。"""
        if not route.target:
            return None
        return {"id": route.target.provider.id, "stamp": route.target.provider.stamp}

    def settings(self) -> dict[str, Any]:
        search = self.search.enabled and (bool(self.search.encrypted) or _exists(self.bocha_path))
        flags: dict[str, Any] = {
            "search": search,
            "web": search and self.web.enabled and bool(self.web_hosts),
            "document": self.document.enabled
            and bool(self.upload_hosts and self.result_hosts)
            and (bool(self.document.encrypted) or _exists(self.mineru_path)),
        }
        for name, route in (("search", self.search), ("document", self.document)):
            if flags[name] and route.target:
                flags[name + "_recipient"] = self.recipient(route)
        return flags

    def supports(self, sources: dict[str, Any]) -> bool:
        flags = self.settings()
        return (
            (
                not sources.get("public_query")
                or (flags["search"] and sources.get("search_recipient") == self.recipient(self.search))
            )
            and (not sources.get("read_web") or flags["web"])
            and (
                not sources.get("document_id")
                or (flags["document"] and sources.get("document_recipient") == self.recipient(self.document))
            )
        )


def source_config(tenant_id: str, session: Session) -> SourceConfig:
    policy = load_policy()
    try:
        limit = int(os.getenv("QXB_EVIDENCE_DAILY_RUN_LIMIT", "0"))
    except ValueError:
        limit = 0
    if (
        os.getenv("QXB_DECISION_EVIDENCE_ENABLED") != "1"
        or not 1 <= limit <= 1000
        or not policy.enabled
        or tenant_id not in policy.allowed_tenants
    ):
        return SourceConfig("", "", (), (), (), 0)
    routes = published(session, ("search", "web", "document"))
    pdf = routes["document"].target
    return SourceConfig(
        "" if routes["search"].target else os.getenv("QXB_BOCHA_KEY_FILE", ""),
        "" if pdf else os.getenv("QXB_MINERU_KEY_FILE", ""),
        routes["web"].hosts or _hosts("QXB_EVIDENCE_WEB_HOSTS"),
        pdf.uploads if pdf else _hosts("QXB_MINERU_UPLOAD_HOSTS"),
        pdf.results if pdf else _hosts("QXB_MINERU_RESULT_HOSTS"),
        limit,
        routes["search"],
        routes["web"],
        routes["document"],
    )
