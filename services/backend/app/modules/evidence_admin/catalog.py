"""资料服务的部署信任边界。HTTP 参数只能选择已有条目，不能增加收件人。

目录是无密钥的短 JSON，每次验证重新解析以便进程间配置不一致时拒绝旧快照。
默认服务不依赖此目录；已发布的扩展项失效时必须阻断，不得退回内置服务。
"""

from dataclasses import dataclass
import hashlib
import json
import os
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.modules.task_execution.domain import ExecutionError
from app.providers.adapters.evidence_http import safe_host
from .schemas import Kind, Provider


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    kind: Literal["search", "document"]
    id: str
    host: str
    adapter: Literal["bocha_v1", "search_json_v1", "mineru_v4"]
    upload_hosts: list[str] = Field(default_factory=list, max_length=20)
    result_hosts: list[str] = Field(default_factory=list, max_length=20)


@dataclass(frozen=True)
class Target:
    """发送端只接受校验过的规范域名及固定协议，PDF 签名链不与别家合并。"""

    kind: Kind
    provider: Provider
    host: str
    uploads: tuple[str, ...]
    results: tuple[str, ...]


_PATHS = {"bocha_v1": "/v1/web-search", "search_json_v1": "/v1/search", "mineru_v4": "/api/v4"}


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # 拒绝重复键，避免运维看到的首个 host 与解析器使用的末个 host 不同。
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def _target(entry: _Entry) -> Target:
    pdf = entry.kind == "document"
    if pdf != (entry.adapter == "mineru_v4") or entry.id in {"default", "builtin"}:
        raise ValueError
    for hosts in (entry.upload_hosts, entry.result_hosts):
        if bool(hosts) != pdf or len(set(hosts)) != len(hosts):
            raise ValueError
    for host in (entry.host, *entry.upload_hosts, *entry.result_hosts):
        if not safe_host(host) or host == "home.arpa" or host.endswith(".home.arpa"):
            raise ValueError
    endpoint = "https://" + entry.host + _PATHS[entry.adapter]
    # 接口、上传或结果名单任一变化都视为不同接收方，即便展示标识不变。
    canonical = json.dumps([entry.model_dump(), endpoint], sort_keys=True, separators=(",", ":"))
    provider = Provider(
        id=entry.id,
        adapter=entry.adapter,
        endpoint=endpoint,
        stamp=hashlib.sha256(canonical.encode()).hexdigest(),
    )
    return Target(entry.kind, provider, entry.host, tuple(entry.upload_hosts), tuple(entry.result_hosts))


def catalog(kind: Kind) -> tuple[Target, ...]:
    """目录全量校验，禁止重名、内置域名别名及隐式覆盖。错误时不打印原始配置。"""
    raw = os.getenv("QXB_EVIDENCE_PROVIDERS", "")
    if not raw or len(raw) > 32768 or kind not in ("search", "document"):
        return ()
    try:
        rows = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(rows, list) or len(rows) > 32:
            return ()
        targets = [_target(_Entry.model_validate(item)) for item in rows]
        if len({t.provider.id for t in targets}) != len(targets):
            return ()
        hosts = {t.host for t in targets}
        if len(hosts) != len(targets) or hosts & {"api.bocha.cn", "mineru.net"}:
            return ()
        return tuple(t for t in targets if t.kind == kind)
    except (ValueError, ValidationError, RecursionError):
        return ()


def resolve(kind: Kind, selected: Provider) -> Target:
    """只用本机匹配出的记录构造客户端。未知供应商绝不解释为默认路由。"""
    for target in catalog(kind):
        if selected == target.provider:
            return target
    raise ExecutionError("EVIDENCE_PROVIDER_INVALID", 422)
