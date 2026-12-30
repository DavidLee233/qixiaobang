"""运行账号仓储：每条SQL同时约束企业和所有者，RLS是额外防线。

不持有厂商密钥，不执行网络IO，不自行commit。写入前由公开workspace授权
端口持有同一所有者锁；取消再锁任务行，事件与状态同事务写入。唯一约束冲突
继续交给事务错误映射，绝不能吞掉后提交半份消息。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from .domain import require
from .models import ChatEvent, ChatRun, now


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def scoped(self) -> Any:
        # 同一事务可能在获取本人作用域锁前读过任务。READ COMMITTED 的新语句
        # 能看见接管者刚提交的终态，但 ORM 默认仍复用旧对象，必须同步刷新字段。
        return (
            select(ChatRun)
            .execution_options(populate_existing=True)
            .where(
                ChatRun.tenant_id == self.actor.tenant_id,
                ChatRun.owner_id == self.actor.user_id,
            )
        )

    @staticmethod
    def view(row: ChatRun) -> dict[str, Any]:
        return {column.name: getattr(row, column.name) for column in row.__table__.columns}

    def find(self, conversation_id: str, client_id: str) -> dict[str, Any] | None:
        row = self.session.scalar(
            self.scoped().where(
                ChatRun.conversation_id == conversation_id,
                ChatRun.client_id == client_id,
            )
        )
        return self.view(row) if row else None

    def get(self, run_id: str) -> dict[str, Any]:
        row = self.session.scalar(self.scoped().where(ChatRun.id == run_id))
        require(row is not None, 404, "CHAT_NOT_FOUND", "任务不存在或不可访问")
        assert row is not None
        return self.view(row)

    def list_runs(self, conversation_id: str, offset: int, limit: int) -> list[dict[str, Any]]:
        rows = self.session.scalars(
            self.scoped()
            .where(ChatRun.conversation_id == conversation_id)
            .order_by(ChatRun.created_at.desc(), ChatRun.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return [self.view(row) for row in rows]

    def event(self, row: ChatRun) -> None:
        self.session.add(
            ChatEvent(
                tenant_id=row.tenant_id,
                owner_id=row.owner_id,
                run_id=row.id,
                sequence=row.version,
                status=row.status,
            )
        )
        self.session.flush()

    def add(self, values: dict[str, Any]) -> dict[str, Any]:
        row = ChatRun(tenant_id=self.actor.tenant_id, owner_id=self.actor.user_id, **values)
        self.session.add(row)
        self.session.flush()
        self.event(row)
        return self.view(row)

    def cancel(self, run_id: str) -> dict[str, Any]:
        return self.transition(run_id, "cancelled", None)

    def transition(
        self, run_id: str, status: str, error_code: str | None, answer: str | None = None
    ) -> dict[str, Any]:
        """仅应用内部调用；调用者先持所有者锁，任务状态与事件序号同事务改变。"""
        row = self.session.scalar(self.scoped().where(ChatRun.id == run_id).with_for_update())
        require(row is not None, 404, "CHAT_NOT_FOUND", "任务不存在或不可访问")
        assert row is not None
        row.status, row.error_code, row.version, row.updated_at = status, error_code, row.version + 1, now()
        row.answer = answer
        self.event(row)
        return self.view(row)

    def events(self, run_id: str, after: int, limit: int) -> list[dict[str, Any]]:
        rows = self.session.scalars(
            select(ChatEvent)
            .where(
                ChatEvent.tenant_id == self.actor.tenant_id,
                ChatEvent.owner_id == self.actor.user_id,
                ChatEvent.run_id == run_id,
                ChatEvent.sequence > after,
            )
            .order_by(ChatEvent.sequence)
            .limit(limit)
        )
        return [
            {"sequence": row.sequence, "status": row.status, "created_at": row.created_at} for row in rows
        ]
