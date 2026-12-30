"""把本人明确确认的复盘经验写入当前企业的个人记忆，不依赖复盘实体或共享卡片。

复盘服务负责锁定待确认版本、核实行动已验收、本人仍在职且有派发及审批权限，
并处理请求键重放。只有首次明确确认才调用本桥，改稿、放弃及重放均不创建记忆。
工作区只接收手写经验、适用条件、有效日期和反查编号，不读取原始行动或决定。
"""

from datetime import UTC, date, datetime, time
import re

from sqlalchemy.orm import Session

from app.core import Principal
from .application import Workspace
from .domain import now, require
from .infrastructure import IdentityAdapter, Repository
from .public import require_processing_allowed


def save_review_memory(
    session: Session,
    actor: Principal,
    *,
    review_id: str,
    lesson: str,
    conditions: str,
    valid_until: date,
) -> str:
    """返回新记忆编号，供调用方在同一事务写回复盘的 memory_id。

    认证主体及租户上下文由调用方提供。先锁本人并刷新同意和注销状态，锁后再验
    期限，防止等待期间跨过北京午夜。沿用手工记忆的写入、版本历史及失效流程。
    本桥不提交或补偿删除，业务拒绝抛 WorkspaceError，存储异常原样上抛，外层
    事务统一回滚复盘、记忆和历史，避免留下未确认的个人经验。
    """
    require(
        actor.role == "admin" and bool(actor.tenant_id and actor.user_id),
        403,
        "not_dispatcher",
        "当前身份不能确认复盘经验",
    )
    require_processing_allowed(session, actor)
    # 一次验收对应一份复盘，编号就是行动编号。只供本人反查，打开原复盘时仍须
    # 由复盘服务重新授权。编号不能充当消息 ID，也不随记忆摘录发给模型。
    require(
        isinstance(review_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,36}", review_id) is not None,
        422,
        "invalid_review_id",
        "复盘编号无效",
    )
    require(
        all(
            isinstance(s, str) and 1 <= len(s.strip()) <= 1000 and "\x00" not in s
            for s in (lesson, conditions)
        ),
        422,
        "invalid_review_memory",
        "请分别填写 1 至 1000 字的经验和适用条件",
    )
    require(type(valid_until) is date, 422, "invalid_expiry", "请提供经验有效日期")
    # 记忆在 now >= valid_until 时失效。北京次日 00:00 恰为所选日期的 UTC 16:00，
    # 直接构造排他上界可覆盖最后一微秒、跨年及 date.max，无需系统时区数据库。
    expiry = datetime.combine(valid_until, time(16, tzinfo=UTC))
    # 日期格式错误属于输入问题，已保存的草稿在确认时过期则沿用复盘的冲突码。
    require(expiry > now(), 409, "lesson_expired", "经验已过期，请先修改有效期并重新核对")

    workspace = Workspace(
        Repository(session, actor.tenant_id, actor.user_id),
        Repository(session, actor.tenant_id, ""),
        actor.role,
        IdentityAdapter(session, actor.user_id),
    )
    # 仅以普通手工记忆进入本人召回。原审批被撤销或原卡修订后，个人经验仍按
    # 自己的有效期、启停与删除状态控制。不会创建候选、共享副本或触发外部调用。
    row = workspace.save_memory(
        {
            "category": "business",
            "key": "经营复盘经验",
            "value": f"适用条件：{conditions.strip()}\n经验：{lesson.strip()}",
            "valid_until": expiry.isoformat(),
        },
        "active",
        source_review_id=review_id,
    )
    return str(row["id"])
