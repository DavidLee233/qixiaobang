"""组合根公开函数；同事务 enqueue，不向业务方暴露候选 ORM。

主代理在 chat.create 和 legacy append_message 持久化 user 消息后调用 enqueue；
worker从认证主体目录派发本地process_subject或逐条确认的process_model。
接口无正文、任意租户和任意状态参数，不能把调度唤醒当作新增外发授权。
"""

from collections.abc import Callable
from typing import Any
import logging
from app.identity import maintenance_subjects
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from app.core import Principal, engine
from app.operations import context
from app.modules.workspace.memory_access import MemoryAccess
from .application import Candidates
from .infrastructure import Repository
from .extraction import LocalExtractor
from .ports import Extractor


class CandidateService(Candidates):
    """读取投影装配：候选与受管意图分开，既有候选确认接口保持兼容。

    返回安全状态和是否允许逐条确认，不返回原文、Prompt、路由或凭据。
    模型开关只开放按钮，不为旧auto_extract队列授予新的收费执行权限。
    """

    def __init__(self, session: Session, actor: Principal):
        super().__init__(Repository(session, actor), MemoryAccess(session, actor))
        self.session, self.actor = session, actor

    def read(self, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        from .managed import ManagedExtraction, enabled
        from .domain import CandidateError
        from .extraction import safe_statement

        result = super().read(page, page_size)
        managed = ManagedExtraction(self.session, self.actor)
        available = enabled(managed.actor)
        result["model_extraction_enabled"] = available
        for item in result["items"]:
            try:
                item["model_run"] = managed.read(item["id"])
            except CandidateError as exc:
                if exc.code != "model_extraction_not_found":
                    raise
                item["model_run"] = None
            item["can_extract_model"] = False
            if available and item["model_run"] is None and item["status"] in {"queued", "unsupported"}:
                candidate = self.store.get(item["id"])
                snapshot = self.current(candidate)
                item["can_extract_model"] = bool(
                    snapshot
                    and safe_statement(snapshot["content"])
                    and LocalExtractor()(snapshot["content"]).fact is None
                )
        return result


def service(session: Session, actor: Principal) -> Candidates:
    return CandidateService(session, actor)


def close_model_usage(
    session: Session,
    actor: Principal,
    identifier: str,
    state: str,
    lease_token: str | None,
    source_fingerprint: str,
) -> None:
    """仅运营结案组合根调用；宿主核对unknown/review，不恢复候选或重新发送。"""
    from .managed import ManagedExtraction

    ManagedExtraction(session, actor).close_usage(identifier, state, lease_token, source_fingerprint)


def enqueue(session: Session, actor: Principal, message_id: str) -> dict[str, Any] | None:
    """无单独 commit；用户消息回滚时候选也回滚。无授权返回 None，不阻止普通发言。"""
    return service(session, actor).enqueue(message_id)


def process_subject(
    actor: Principal,
    *,
    database: Engine | None = None,
    set_context: Callable[[Session, Principal], Any] = context,
    extractor: Extractor | None = None,
) -> bool:
    """一次最多一条；取快照/完成各用独立短事务，提取时无 Session 或 scope 锁。

    生产由 identity.maintenance_subjects 提供主体，默认 context 设置事务级 RLS；
    应用两次检查身份、来源和授权。默认只运行 LocalExtractor；extractor 参数
    是模块内合成验证注入点，不读取环境开关/厂商配置。受管模型由process_model
    独立处理，不能使用本地队列的可重复计算语义；本函数失败不自动切换模型。
    提取失败不改queued，不重试不降级；完成失败全部回滚。
    """
    with Session(database or engine) as session, session.begin():
        set_context(session, actor)
        work = service(session, actor).prepare_one()
    if work is None:
        return False
    if work.content is None:
        return True
    # 此处上一个会话已关闭，事务锁已释放；绝不将 Session/仓储交给策略。
    strategy = extractor if extractor is not None else LocalExtractor()
    result = strategy(work.content)
    with Session(database or engine) as session, session.begin():
        set_context(session, actor)
        return service(session, actor).complete_one(work, result)


def redact_account(session: Session, actor: Principal) -> int:
    """经已授权账号清理组合根调用；清掉 pending 事实，保留最小幂等元数据。

    注销之后不可调用 snapshot 取得提取权限；只用 workspace 本人 scope 锁。
    """
    from app.modules.workspace.memory_access import MemoryAccess

    access = MemoryAccess(session, actor)
    access.lock()
    from .managed import ManagedExtraction

    ManagedExtraction(session, actor).cancel_all()
    repository = Repository(session, actor)
    rows = repository.rows()
    changed = 0
    for row in rows:
        if row["fact"] is not None or row["status"] in ("queued", "pending"):
            repository.change(row["id"], fact=None, status="stale", reason="account_cleanup")
            changed += 1
    return changed


def process_batch() -> dict[str, int]:
    """可信身份目录每页 100 主体，一轮最多处理 20 条已持久化候选。

    目录只读取身份ID；正文只在各执行器自己的事务级RLS下读取。
    一个主体异常不会扩大授权或阻塞其它主体，日志只保留错误类型；同主体每轮
    最多一条。本地失败可重算；模型许可后失败只能未知结案，不自动重发。
    """
    processed, failed, offset = 0, 0, 0
    while processed < 20:
        with Session(engine) as session:
            actors = maintenance_subjects(session, offset)
        for actor in actors:
            try:
                # 模型意图只能来自本人HTTP逐条确认。停用时仍需唤醒以释放未发预算，
                # 过期已许可进入未知，不因开关关闭跳过必要账务维护。
                from .infrastructure import ModelStore
                from .worker import process_model

                with Session(engine) as session, session.begin():
                    context(session, actor)
                    identifiers = ModelStore(session, actor).pending(limit=1)
                if identifiers:
                    processed += int(process_model(lambda: Session(engine), actor, identifiers[0]))
                else:
                    processed += int(process_subject(actor))
            except Exception as exc:
                failed += 1
                logging.getLogger(__name__).warning(
                    "memory_candidate_failed error_type=%s", type(exc).__name__
                )
            if processed >= 20:
                break
        if len(actors) < 100 or processed >= 20:
            break
        offset += 100
    return {"processed": processed, "failed": failed}
