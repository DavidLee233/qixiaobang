"""受控维护用例和CLI：只允许已获数据库权限的本机/容器操作者使用。

没有HTTP管理后门。操作者必须指定虚构/已授权目标、执行人和原因；清理任务
按租户+用户逐个执行，失败不扩大范围。文件删除遵循先提交意图、再物理回收。
账本/身份保留与备份删除未验收时不宣称账号全量清除。
"""

import argparse
import json
import os
from uuid import UUID
from typing import Any
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.core import engine, Principal
from app.modules.workspace.application import Workspace
from app.modules.workspace.infrastructure import Repository, IdentityAdapter
from app.modules.commerce.application import Commerce, cleanup_files, prepare_cleanup


def context(session: Session, actor: Principal) -> Workspace:
    """组合维护端口；事务局部作用域不会泄漏到连接池下一位用户。"""
    from app.account_cleanup import redact_ai_data

    session.execute(
        text(
            "SELECT set_config('qxb.tenant',:tenant,true),set_config('qxb.user',:user,true),set_config('qxb.role',:role,true)"
        ),
        {"tenant": actor.tenant_id, "user": actor.user_id, "role": actor.role},
    )
    return Workspace(
        Repository(session, actor.tenant_id, actor.user_id),
        Repository(session, actor.tenant_id, ""),
        actor.role,
        IdentityAdapter(session, actor.user_id),
        account_cleaner=lambda: redact_ai_data(session, actor),
    )


def cleanup_account(actor: Principal, executor: str, reason: str) -> dict[str, Any]:
    """两事务清理，只有已确认注销并停用的目标可执行；可中断后重跑。

    第一事务抹去本地工作区正文和历史快照，并记录文件删除意图；第二事务才删
    真实文件。第二步失败时第一步仍生效、文件不可下载但容量不提前释放。
    备份/身份与账本留存尚未审定，整体注销维持blocked并明确剩余事项。
    """
    with Session(engine) as session, session.begin():
        ws = context(session, actor)
        ws.cleanup_local_account(executor, reason)
        svc = Commerce(session, actor, "account-cleanup")
        offset = 0
        while True:
            files = svc.list_files(offset=offset, limit=100)
            for file in files:
                if file["state"] in {"uploading", "ready"}:
                    svc.remove("account-delete:" + file["id"], file["id"])
            if len(files) < 100:
                break
            offset += 100
    with Session(engine) as session, session.begin():
        ws = context(session, actor)
        result = cleanup_files(session, actor)
        current = ws.store.rows("DeletionRequest")[0]
        ws.store.change(
            "DeletionRequest",
            current["id"],
            current["version"],
            {
                **current["data"],
                "commerce_cleanup_complete": True,
                "blocked_reason": "identity_ledger_shared_company_and_backup_retention_review",
                "file_cleanup": result,
            },
            "blocked",
        )
        return {
            "local_content_cleaned": True,
            "files_cleaned": result,
            "complete": False,
            "remaining": "identity_ledger_shared_company_and_backup_retention_review",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=["cleanup-account", "cleanup-files", "feedback-list", "feedback-resolve", "retry-task"],
    )
    for name in ("tenant", "user", "executor", "reason"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--id")
    parser.add_argument("--resolution")
    args = parser.parse_args()
    if not os.environ.get("DATABASE_URL"):
        parser.error("DATABASE_URL is required")
    UUID(args.tenant)
    UUID(args.user)
    if not args.executor.strip() or not args.reason.strip():
        parser.error("executor and reason are required")
    actor = Principal(args.user, args.tenant, "admin")
    result: Any
    if args.command == "cleanup-account":
        result = cleanup_account(actor, args.executor, args.reason)
    elif args.command == "cleanup-files":
        with Session(engine) as session, session.begin():
            context(session, actor)
            prepare_cleanup(session, actor)
        with Session(engine) as session, session.begin():
            context(session, actor)
            result = cleanup_files(session, actor)
    else:
        with Session(engine) as session, session.begin():
            ws = context(session, actor)
            if args.command == "feedback-list":
                result = ws.store.rows("Feedback")
            elif args.command == "feedback-resolve":
                if not args.id or not args.resolution or len(args.resolution) > 4000:
                    parser.error("id and resolution (<=4000) required")
                ws.store.lock()
                row = ws.store.get("Feedback", args.id)
                result = ws.store.change(
                    "Feedback",
                    row["id"],
                    row["version"],
                    {
                        **row["data"],
                        "resolution": args.resolution,
                        "executor": args.executor,
                        "reason": args.reason,
                    },
                    "resolved",
                )
                ws.store.revision("Feedback", result)
            else:
                if not args.id:
                    parser.error("id required")
                row = ws.store.get("Task", args.id)
                result = ws.retry_task(args.id, row["version"])
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
