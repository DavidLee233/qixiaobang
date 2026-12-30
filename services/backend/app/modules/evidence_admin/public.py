"""决策和自动情报共用的发布策略。这里没有平台写入口，也不返回草稿。

部署者仍决定哪些企业可用、哪些域名可访问及最大用量。调用方在通过这些
总开关后才加载发布行。只把已使用能力的发布代次和部署摘要冻结到任务，
密文仅在受信工作进程内短暂持有，实际出站前通过授权检查才解密。
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
import hashlib
import json

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.model_admin.public import platform_scope
from app.modules.model_admin.vault import VaultUnavailable
from app.modules.task_execution.domain import ExecutionError
from app.providers.common import ErrorCode, ProviderError
from app.providers.retrieval import SearchProvider
from app.providers.adapters.evidence_http import EvidenceHttp

from .metering import CallDenied as CallDenied, Origin, finish, lock_kind, reserve
from .catalog import Target
from .credentials import open_key
from .models import EvidenceConfig
from .policy import storage_ready, validate
from .schemas import DEFAULT_LIMITS, Kind as Kind, Limits, Options


@dataclass(frozen=True)
class Route:
    """零代次沿用部署。大于零的停用、非法或密钥失效配置不能静默退回部署。"""

    version: int = 0
    enabled: bool = True
    timeout: int = 8
    runs: int = 1000
    scans: int = 24
    hosts: tuple[str, ...] = ()
    encrypted: str | None = field(default=None, repr=False)
    limits: Limits = DEFAULT_LIMITS
    target: Target | None = None

    def credential(self) -> str:
        """仅在有密文时调用。解密失败不把路径、密文或异常详情交给上层。"""
        if self.enabled and self.encrypted:
            try:
                return open_key(self.encrypted, self.target.provider if self.target else None)
            except VaultUnavailable:
                pass
        raise ProviderError(ErrorCode.NOT_CONFIGURED)


def partner_search(
    target: Target, key: str, timeout: int, *, http: EvidenceHttp | None = None
) -> SearchProvider:
    """决策、情报与内存探针共用协议分派。没有通用兜底，禁止未知协议借用内置凭据。"""
    from app.providers.adapters.web_evidence import BochaSearch, JsonSearch

    if target.kind == "search":
        if target.provider.adapter == "search_json_v1":
            return JsonSearch(key, api_host=target.host, timeout_limit=timeout, http=http)
        if target.provider.adapter == "bocha_v1":
            return BochaSearch(key, api_host=target.host, timeout_limit=timeout, http=http)
    raise ProviderError(ErrorCode.NOT_CONFIGURED)


def _route(kind: Kind, version: int, raw: object, key: str | None) -> Route:
    disabled = Route(version, False)
    if not version:
        return Route() if raw is None and key is None else disabled
    if raw is None:
        return disabled
    try:
        options = Options.model_validate(raw)
        target = validate(kind, options)
    except (ValidationError, ExecutionError):
        return disabled
    if (options.credential == "vault") != bool(key) or (key and not storage_ready()):
        return disabled
    return Route(
        version,
        True,
        options.timeout_seconds,
        options.daily_runs,
        options.daily_scans,
        tuple(options.hosts),
        key,
        options.limits,
        target,
    )


def published(session: Session, kinds: tuple[Kind, ...]) -> dict[Kind, Route]:
    """按一次查询取发布值，不经 ORM 身份缓存。事务仍由业务调用方掌握。

    先在原权限下刷新调用方变更，防止平台临时作用域意外提升待写数据权限。
    缺行使用旧部署。数据库异常直接传播，绝不当作缺行放行。
    """
    session.flush()
    with platform_scope(session):
        rows = session.execute(
            select(
                EvidenceConfig.kind,
                EvidenceConfig.published_version,
                EvidenceConfig.published,
                EvidenceConfig.published_key,
            ).where(EvidenceConfig.kind.in_(kinds))
        ).all()
    active = {kind: _route(kind, version, raw, key) for kind, version, raw, key in rows}
    return {kind: active.get(kind, Route()) for kind in kinds}


@contextmanager
def metered_call(
    factory: Callable[[], Session],
    authorize: Callable[[Session], None],
    origin: Origin,
    run_id: str,
    kind: Kind,
    step: int,
    route: Route,
    *,
    ocr_tenant: str | None = None,
) -> Iterator[None]:
    """跨模块唯一出站计量入口，按业务身份 → 平台能力的固定锁顺序执行。

    调用方负责在 authorize 内设置身份并重验任务、授权与来源。先刷新这些
    写入，再拿能力锁重读发布版，防止等待时管理员停用或换价。拿不到额度
    则连同自动情报的派发标记一起回滚。只有提交成功、连接关闭才交给适配器。
    """
    with factory() as session, session.begin():
        authorize(session)
        session.flush()
        lock_kind(session, kind)
        current = published(session, (kind,))[kind]
        if not current.enabled or current != route:
            raise CallDenied("external_sources_preflight_failed")
        if kind == "ocr" and (not ocr_tenant or not current.version):
            raise CallDenied("external_sources_preflight_failed")
        scope = hashlib.sha256(("ocr:" + ocr_tenant).encode()).hexdigest() if ocr_tenant else None
        reserve(session, origin, run_id, kind, step, current.version, current.limits, scope, current.runs)
    returned = False
    try:
        yield
        returned = True
    finally:
        # 不复用原任务会话：业务授权被撤销也要记录已经发生的调用。若写回
        # 失败，已提交许可仍占日预算，租约到期后按未知处理，不自动重试。
        with factory() as session, session.begin():
            finish(session, origin, run_id, kind, step, returned)


def file_generation(path: str) -> tuple[int, int, int, int] | None:
    """只取本地挂载文件代次，不读取 Key。元数据相同的原地改写仍需运维主动换版。"""
    try:
        source = Path(path)
        if path and source.is_file():
            info = source.stat()
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
    except (OSError, ValueError):
        pass
    return None


def deployment_stamp(route: Route, path: str, hosts: tuple[str, ...], limit: int) -> str:
    """任务只记录摘要，不存凭据或文件路径。新发布即使字段相同也产生不同代次。"""
    ref = None if route.encrypted else (path, file_generation(path))
    values: tuple[object, ...] = (route.version, route.enabled, route.timeout, ref, hosts, limit)
    if route.target:
        values += (route.target.provider.stamp,)
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()
