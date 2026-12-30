"""共享基础设施契约：仅承载数据库、身份上下文、错误与请求事务。"""

import os
import re
from dataclasses import dataclass
from collections.abc import Generator
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session


class Base(DeclarativeBase):
    pass


engine = create_engine(
    os.environ.get("DATABASE_URL", "postgresql+psycopg://qxb:qxb@localhost:15432/qxb"), pool_pre_ping=True
)


def db() -> Generator[Session, None, None]:
    """一个请求一个事务；异常统一回滚，用例可 flush 但不得私自 commit。"""
    with Session(engine) as session:
        with session.begin():
            yield session


@dataclass(frozen=True)
class Principal:
    user_id: str
    tenant_id: str
    role: str


bearer = HTTPBearer(auto_error=False)


def principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(db),
) -> Principal:
    """真实令牌由 identity 模块验证；当前请求再确认会话和成员未撤销。"""
    from app.identity import authenticate

    if credentials is None:
        raise HTTPException(401, "请先登录")
    actor = authenticate(session, credentials.credentials)
    session.execute(
        text(
            "SELECT set_config('qxb.tenant', :tenant, true), set_config('qxb.user', :user, true), set_config('qxb.role', :role, true)"
        ),
        {"tenant": actor.tenant_id, "user": actor.user_id, "role": actor.role},
    )
    # 写守卫覆盖文件/账本等其它模块，不能仅靠资料页面隐藏按钮。
    # 同意恢复、退出和注销是行使权利的入口；其余写请求与撤回持相同作用域锁，
    # 避免先检查同意再被并发撤回后继续处理。一般GET保留查询和诊断能力；
    # 商业摘要/推荐查询会惰性建账、回收过期预算或领取推荐奖励，属于有副作用
    # 的现有读取用例，撤回后同样禁止。纯历史流水读取不触发这些处理。
    exempt = {
        "/api/v1/settings/consent",
        "/api/v1/settings/consent/withdraw",
        "/api/v1/settings/account-deletion",
        "/api/v1/auth/logout",
        "/api/v1/auth/logout-current",
    }
    effectful_reads = {"/api/v1/commerce/summary", "/api/v1/commerce/referrals"}
    guarded = request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path in effectful_reads
    # 已产生的用量是平台账务维护义务，核对接口不处理目标私人正文，也不要求
    # 目标重新同意 AI。它自行校验平台运营身份并只锁目标 scope；不能先锁运营
    # 人自身再锁目标，避免两个运营人员互相核对时形成相反锁序。仅豁免这个
    # 确切 POST 路径，绝不将整个 admin 前缀作为通用写守卫例外。
    usage_maintenance = (
        request.method == "POST"
        and re.fullmatch(r"/api/v1/admin/(?:chat|task)-usage/[A-Za-z0-9-]{1,36}/resolve", request.url.path)
        is not None
    )
    if guarded and request.url.path not in exempt and not usage_maintenance:
        from app.modules.workspace.public import require_processing_allowed
        from app.modules.workspace.domain import WorkspaceError

        try:
            require_processing_allowed(session, actor)
        except WorkspaceError as exc:
            raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc
    return actor


def fail(status: int, message: str) -> None:
    raise HTTPException(status, message)
