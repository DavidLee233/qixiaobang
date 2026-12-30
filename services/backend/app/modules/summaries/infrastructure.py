"""综合评价仓储。所有读取和清理显式限定企业与本人，生产库另有强制行级策略。"""

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.core import Principal
from .domain import SummaryError, require
from .models import SummaryVersion as Row


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def owned(self) -> Select[tuple[Row]]:
        return select(Row).where(Row.tenant_id == self.actor.tenant_id, Row.owner_id == self.actor.user_id)

    def latest(self, matter_id: str, matter_version: int) -> Row | None:
        """只查指定批准轮次的最后一次评价，不复用该事项旧轮次的分析。"""
        return self.session.scalar(
            self.owned()
            .where(Row.matter_id == matter_id, Row.matter_version == matter_version)
            .order_by(Row.version.desc())
            .limit(1)
        )

    def replay(self, key: str, digest: str) -> bool:
        """请求键属于当前企业下的本人。复用键必须指向同一决定、输入快照和完整意图。"""
        prior = self.session.scalar(self.owned().where(Row.request_key == key).with_only_columns(Row.digest))
        require(
            prior is None or prior == digest, 409, "summary_key_conflict", "请求编号已用于其他评价，请刷新"
        )
        return prior is not None

    def append(self, row: Row) -> None:
        """仅刷新不提交。已知并发唯一冲突交给外层回滚，未知存储错误原样抛出。"""
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError as exc:
            name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            duplicate = self.session.get_bind().dialect.name == "sqlite" and str(exc.orig) in {
                "UNIQUE constraint failed: business_summary.matter_id, business_summary.matter_version, business_summary.version",
                "UNIQUE constraint failed: business_summary.tenant_id, business_summary.owner_id, business_summary.request_key",
            }
            if duplicate or name in {"business_summary_pkey", "uq_summary_request"}:
                raise SummaryError(409, "summary_conflict", "评价已更新，请刷新核对") from exc
            raise

    def clear(self) -> int:
        """注销清除本人所有历史版本，包括已因事项改版而不能再打开的评价。"""
        return len(
            self.session.scalars(
                delete(Row)
                .where(Row.tenant_id == self.actor.tenant_id, Row.owner_id == self.actor.user_id)
                .returning(Row.version)
            ).all()
        )
