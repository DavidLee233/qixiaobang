"""经营事项的私有来源校验桥。只核对引用，不向决策卡复制消息、文件或任务成果。"""

from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from app.identity import processing_identity_active
from app.modules.task_execution.public import ExecutionError
from . import models as m
from .application import Workspace
from .domain import WorkspaceError, require
from .infrastructure import IdentityAdapter, Repository
from .task_flow import TaskFlow


def _check_version(expected: object, current: int) -> None:
    # JSON 布尔值、浮点数在 Python 中可能与整数相等，不能据此认定版本一致。
    require(
        type(expected) is int and expected > 0 and expected == current,
        409,
        "version_conflict",
        "事项来源版本已变化，请刷新后重新选择",
    )


def _validate_source(flow: TaskFlow, source: dict[str, Any]) -> dict[str, Any]:
    """在本人锁内重读来源。先判断可见性，再报告版本冲突，避免泄露他人的版本。"""
    kind, identifier = source.get("kind"), source.get("id")
    if (
        kind not in ("message", "meeting", "report", "intelligence")
        or not isinstance(identifier, str)
        or not identifier.strip()
        or "\x00" in identifier
    ):
        raise WorkspaceError(404, "not_found", "事项来源不存在或不可访问")
    # row 同时限定企业和本人并强制刷新，避免复用 Session 中删除或改版前的对象。
    # 会话和消息分别验权，不能借一条仍存活的孤立消息引用其他成员的私聊。
    if kind == "message":
        message = flow.access.row(m.Message, identifier)
        conversation = flow.access.row(m.Conversation, message.conversation_id)
        content = message.data.get("content")
        require(
            message.status == conversation.status == "active"
            and message.data.get("role") == "user"
            and isinstance(content, str)
            and bool(content.strip()),
            404,
            "not_found",
            "事项来源不存在或不可访问",
        )
        _check_version(source.get("version"), message.version)
        return {}

    task = flow.access.row(m.Task, identifier)
    require(task.kind == kind and task.status != "deleted", 404, "not_found", "事项来源不存在或不可访问")
    # 卡片绑定工作区任务版本。更名也会递增该版本，不能用执行版本或旧归档代替。
    _check_version(source.get("version"), task.version)
    execution_version = task.data.get("execution_version")
    require(
        task.status == "succeeded" and type(execution_version) is int and execution_version > 0,
        409,
        "source_unavailable",
        "任务尚未完成或缺少可核验的成果",
    )
    # 旧占位任务没有执行记录，visible 会直接返回缓存，故上面必须先排除。
    # 对已执行任务逐次重验原音、消息、关注设置及授权代次。即使宿主仍显示成功，
    # 撤权后 visible 也会屏蔽结果。执行版本变化时要求重新选择，不能静默换成果。
    visible = flow.visible(Repository.view(task))
    result = visible["data"].get("result")
    require(
        visible["status"] == "succeeded"
        and visible["data"].get("execution_version") == execution_version
        and isinstance(result, dict)
        and bool(result),
        409,
        "source_unavailable",
        "任务成果已变化或来源已失效，请重新核对",
    )
    return dict(result)


def validate_sources(session: Session, actor: Principal, sources: list[dict[str, Any]]) -> None:
    """常规卡片只验证来源，不把私有成果交给事项读者。"""
    _validated(session, actor, sources)


def intelligence_signal(session: Session, actor: Principal, task_id: str, version: int) -> dict[str, Any]:
    """仅供本人经营分析；实时验权后投影规则、统计口径和数值，不传递私有摘要。"""
    result = _validated(session, actor, [{"kind": "intelligence", "id": task_id, "version": version}])
    judgment, items = result.get("judgment"), result.get("items")
    # 仅保留数值对比必要字段；普通事件仍计入条数，但不虚构数值。
    projections = []
    if isinstance(items, list):
        for item in items:
            fact = item if isinstance(item, dict) else {}
            comparison = fact.get("comparison")
            projections.append(
                {
                    "change_type": fact.get("change_type"),
                    "before": fact.get("before"),
                    "after": fact.get("after"),
                    "comparison": {k: comparison.get(k) for k in ("metric", "period", "unit")}
                    if isinstance(comparison, dict)
                    else {},
                }
            )
    signal = (
        {k: judgment.get(k) for k in ("rule_version", "accepted", "suppressed")}
        if isinstance(judgment, dict)
        else {}
    )
    return {
        "judgment": signal,
        "items": projections if isinstance(items, list) else None,
        "no_update": result.get("no_update"),
    }


def _validated(session: Session, actor: Principal, sources: list[dict[str, Any]]) -> dict[str, Any]:
    """校验全部来源，返回末项成果供单个授权情报分析使用；任一失效则中止。

    调用方提供已设置租户上下文的请求事务。先锁本人并核对处理同意和注销状态，
    再由任务详情按既有顺序取得企业锁。锁持续到外层事项写入提交或回滚，重试时
    重新取证。这里不提交、不创建执行意图、不调用提供方，也不替审批人读取原件。
    """
    if not sources:
        return {}

    # 公开门面可反向装配本桥，延迟导入以避免模块初始化时循环依赖。
    from .public import require_processing_allowed

    try:
        require_processing_allowed(session, actor)
        require(processing_identity_active(session, actor), 404, "not_found", "事项来源不存在或不可访问")
        workspace = Workspace(
            Repository(session, actor.tenant_id, actor.user_id),
            Repository(session, actor.tenant_id, ""),
            actor.role,
            IdentityAdapter(session, actor.user_id),
        )
        flow = TaskFlow(session, actor, workspace)
        result: dict[str, Any] = {}
        for source in sources:
            result = _validate_source(flow, source)
        return result
    except (ExecutionError, WorkspaceError) as exc:
        # 统一隐藏越权、缺行及执行层内部原因。存储故障由上层回滚，不伪装成删源。
        if exc.status in (403, 404):
            raise WorkspaceError(404, "not_found", "事项来源不存在或不可访问") from None
        if isinstance(exc, WorkspaceError) and exc.status == 409:
            raise
        raise WorkspaceError(409, "source_unavailable", "事项来源已失效，请重新核对") from None
