"""受控本机维护入口；凭据只从 DATABASE_URL 读取，无 HTTP 管理后门。

运行者须由操作系统/数据库授予最小权限。每次明确目标 tenant/user、执行人和原因；
使用事务上下文满足运行账号 RLS。跨用户维护必须逐用户显式调用，不使用 BYPASSRLS。
"""

import argparse
import json
import os
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core import Principal
from .application import Commerce, cleanup_files, prepare_cleanup
from .domain import CommerceError
from .config import sandbox_enabled
from .models import Account, Product


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["grant", "product", "cleanup", "cycle-plan"])
    for name in ("tenant", "user", "executor", "reason", "key"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--points", type=int, default=0)
    parser.add_argument("--capacity-bytes", type=int, default=0)
    parser.add_argument("--subscription-days", type=int, default=0)
    parser.add_argument("--product-id")
    parser.add_argument("--name", default="测试商品")
    parser.add_argument("--version", type=int, default=1)
    parser.add_argument("--price-minor", type=int, default=0)
    parser.add_argument("--months", type=int, default=1)
    args = parser.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        parser.error("DATABASE_URL is required")
    UUID(args.tenant)
    UUID(args.user)
    if not args.executor.strip() or not args.reason.strip():
        parser.error("executor and reason are required")
    engine = create_engine(url)
    actor = Principal(args.user, args.tenant, "admin")

    def context(session: Session) -> Commerce:
        session.execute(
            text("SELECT set_config('qxb.tenant', :tenant, true), set_config('qxb.user', :user, true)"),
            {"tenant": args.tenant, "user": args.user},
        )
        return Commerce(session, actor, args.key)

    try:
        # cleanup 第一事务只提交过期资源意图，不能经 summary 附带领奖。
        # 第二事务物理清理并追加幂等审计：失败保留第一步意图，成功同键重放；
        # 不删改旧 Operation，不把两个事务合并，不发放与清理无关的推荐权益。
        if args.command == "cleanup":
            with Session(engine) as session, session.begin():
                context(session)
                prepare_cleanup(session, actor)
            with Session(engine) as session, session.begin():
                svc = context(session)
                result = svc._run(
                    args.key,
                    "cleanup",
                    {"reason": args.reason, "executor": args.executor},
                    lambda account: cleanup_files(session, actor),
                    reason=args.reason,
                    executor=args.executor,
                    reap=False,
                    claim_rewards=False,
                )
        else:
            with Session(engine) as session, session.begin():
                svc = context(session)
                if args.command == "cycle-plan":
                    from .entitlements import Entitlements

                    result = Entitlements(svc).create(
                        args.key, args.points, args.months, reason=args.reason, executor=args.executor
                    )
                elif args.command == "grant":
                    result = svc.grant(
                        args.key,
                        args.points,
                        args.capacity_bytes,
                        args.subscription_days,
                        reason=args.reason,
                        executor=args.executor,
                    )
                else:
                    if not sandbox_enabled():
                        raise CommerceError("SANDBOX_DISABLED", 403)
                    if not args.product_id or args.points <= 0 or args.price_minor < 0 or args.version <= 0:
                        parser.error("product-id, positive points/version and nonnegative price required")
                    if args.months not in (1, 12):
                        parser.error("product months must be 1 or 12")
                    UUID(args.product_id)
                    payload = {
                        "id": args.product_id,
                        "name": args.name,
                        "version": args.version,
                        "points": args.points,
                        "price_minor": args.price_minor,
                        "months": args.months,
                    }

                    def configure(account: Account) -> dict[str, object]:
                        if session.get(Product, args.product_id):
                            raise CommerceError("PRODUCT_VERSION_EXISTS")
                        session.add(Product(**payload, currency="CNY", sandbox=True))
                        return payload | {"sandbox": True}

                    result = svc._run(
                        args.key, "product", payload, configure, reason=args.reason, executor=args.executor
                    )
        print(json.dumps(result, ensure_ascii=False))
    except CommerceError as error:
        parser.exit(1, error.code + "\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
