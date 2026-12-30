"""回执仓储只负责平台审计，不读写问答或商业私表、不提交事务。"""

from typing import Any
from datetime import timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.modules.model_admin.public import platform_scope
from .models import UsageResolution


def public_receipt(row: UsageResolution) -> dict[str, Any]:
    # SQLite 合成库重读会丢失 tzinfo；统一 UTC 字符串保证首次与幂等重放完全一致。
    created = row.created_at.replace(tzinfo=timezone.utc) if row.created_at.tzinfo is None else row.created_at
    return {
        "id": row.id,
        "operator_id": row.operator_id,
        "created_at": created.astimezone(timezone.utc).isoformat(),
        **row.receipt,
    }


class Repository:
    def __init__(self, session: Session):
        self.session = session

    def existing(self, run_id: str, operator_id: str, request_key: str) -> UsageResolution | None:
        with platform_scope(self.session):
            return self.session.scalar(
                select(UsageResolution).where(
                    (UsageResolution.run_id == run_id)
                    | (
                        (UsageResolution.operator_id == operator_id)
                        & (UsageResolution.request_key == request_key)
                    )
                )
            )

    def add(self, row: UsageResolution) -> dict[str, Any]:
        with platform_scope(self.session):
            self.session.add(row)
            self.session.flush()
        return public_receipt(row)

    def history(self, offset: int, limit: int) -> list[dict[str, Any]]:
        with platform_scope(self.session):
            rows = self.session.scalars(
                select(UsageResolution)
                .order_by(UsageResolution.created_at.desc(), UsageResolution.id)
                .offset(offset)
                .limit(limit)
            )
            return [public_receipt(row) for row in rows]
