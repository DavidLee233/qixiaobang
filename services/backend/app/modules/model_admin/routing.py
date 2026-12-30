"""多模型按用途调度：配置面显式绑定，业务面只申请能力与用途。

不做自动跨厂商重试或依赖模型自己选择接收方，避免不可知的隐私转发和费用。
报告等用途的绑定只准备后续执行器，未实现的工作流不能靠路由配置变为可用。
"""

from typing import Any
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.providers.adapters.factory import supports_chat
from .application import audit, control, expect, fail, load_profile
from .models import ModelTaskRoute
from .schemas import TaskPurpose, TaskRoutingInput

PURPOSES: tuple[TaskPurpose, ...] = (
    "decision",
    "report",
    "meeting_summary",
    "memory_extraction",
    "intelligence",
)


def routes(session: Session) -> list[dict[str, Any]]:
    """仅运营入口调用；无绑定项版本为0，明确不以第一条模型自动填充。"""
    rows = {row.purpose: row for row in session.scalars(select(ModelTaskRoute))}
    return [
        {
            "purpose": purpose,
            "version": rows[purpose].version if purpose in rows else 0,
            "profile_id": rows[purpose].profile_id if purpose in rows else None,
        }
        for purpose in PURPOSES
    ]


def set_route(
    session: Session,
    actor_id: str,
    purpose: TaskPurpose,
    values: TaskRoutingInput,
) -> dict[str, Any]:
    """持control锁验证能力/版本再绑定，失败回滚，不读取或回显密钥。"""
    control(session, lock=True)
    row = session.get(ModelTaskRoute, purpose)
    expect(row.version if row else 0, values.version)
    if values.profile_id is not None:
        profile = load_profile(session, values.profile_id)
        if not profile.enabled or not profile.encrypted_key:
            fail(409, "MODEL_NOT_READY", "请选择已启用且配置密钥的模型")
        if not supports_chat(profile.vendor, profile.protocol, profile.output_limit_field):
            fail(422, "MODEL_CAPABILITY_UNSUPPORTED", "此配置不具备当前任务所需的文本生成能力")
    if row is None:
        row = ModelTaskRoute(purpose=purpose, profile_id=values.profile_id)
        session.add(row)
    else:
        row.profile_id, row.version = values.profile_id, row.version + 1
    session.flush()
    audit(session, actor_id, "task_route_update", purpose)
    return {"purpose": purpose, "version": row.version, "profile_id": row.profile_id}
