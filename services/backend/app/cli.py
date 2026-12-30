"""仅容器/本机授权维护可用；不向公网提供运营账号或额度入口。"""

import argparse
import secrets
import uuid
from datetime import timedelta
from sqlalchemy.orm import Session
from app.core import engine
from app.identity import Invite, digest, now


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["invite"])
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--role", choices=["admin", "member"], default="member")
    args = parser.parse_args()
    token = secrets.token_urlsafe(40)
    with Session(engine) as session, session.begin():
        session.add(
            Invite(
                id=str(uuid.uuid4()),
                token_hash=digest(token),
                tenant_id=args.tenant,
                role=args.role,
                expires_at=now() + timedelta(days=2),
            )
        )
    # 仅此维护命令向操作者显示一次性凭证；应用日志不记录凭证。
    print(token)


if __name__ == "__main__":
    main()
