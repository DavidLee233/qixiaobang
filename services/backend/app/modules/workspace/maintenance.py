"""受控本地清理命令；仅运维主机进程使用，不挂公开HTTP。

设置QXB_MAINTENANCE=1、运行角色DATABASE_URL，明确tenant/user和执行原因。
请求必须先通过正常注销流程完成身份确认；命令不能代替用户身份确认。
全部清理与审计同事务，可幂等重跑，不触碰企业共享资料或commerce私表。
"""

import argparse
import json
import os
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import engine, Principal
from app.account_cleanup import redact_ai_data
from .application import Workspace
from .infrastructure import IdentityAdapter, Repository


def main() -> None:
    parser = argparse.ArgumentParser(description="清理已注销账号的工作区私有正文")
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--owner", required=True, type=UUID)
    parser.add_argument("--executor", required=True)
    parser.add_argument("--reason", required=True)
    args = parser.parse_args()
    if os.environ.get("QXB_MAINTENANCE") != "1":
        parser.error("需要受控维护环境QXB_MAINTENANCE=1")
    tenant, owner = str(args.tenant), str(args.owner)
    with Session(engine) as session, session.begin():
        session.execute(
            text("SELECT set_config('qxb.tenant',:tenant,true), set_config('qxb.user',:owner,true)"),
            {"tenant": tenant, "owner": owner},
        )
        ws = Workspace(
            Repository(session, tenant, owner),
            Repository(session, tenant, ""),
            "maintenance",
            IdentityAdapter(session, owner),
            account_cleaner=lambda: redact_ai_data(session, Principal(owner, tenant, "maintenance")),
        )
        result = ws.cleanup_local_account(args.executor, args.reason)
        # 输出只含最小状态/计数，不包含用户正文或令牌。提交失败时不打印成功回执。
    print(
        json.dumps(
            {"id": result["id"], "status": result["status"], "data": result["data"]}, ensure_ascii=False
        )
    )


if __name__ == "__main__":
    main()
