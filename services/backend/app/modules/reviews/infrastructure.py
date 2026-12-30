"""复盘仓储：始终限定本企业本人；仅在通过原行动与批准版本授权后使用。"""

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Select

from app.core import Principal
from .domain import require, ReviewError
from .models import ReviewVersion as Row


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def owned(self) -> Select[tuple[Row]]:
        return select(Row).where(Row.tenant_id == self.actor.tenant_id, Row.owner_id == self.actor.user_id)

    def latest(self, identifier: str) -> Row | None:
        # 主键前缀命中行动，反向读一个版本。不得拼接多个版本的指标与结论。
        return self.session.scalar(
            self.owned().where(Row.action_id == identifier).order_by(Row.version.desc()).limit(1)
        )

    def replay(self, key: str, digest: str) -> bool:
        prior = self.session.scalar(self.owned().where(Row.request_key == key).with_only_columns(Row.digest))
        require(
            prior is None or prior == digest, 409, "review_key_conflict", "请求编号已用于其他复盘操作，请刷新"
        )
        return prior is not None

    def append(self, row: Row) -> None:
        """确认生成的记忆和复盘版本同事务提交。落库失败向外抛错，连同记忆一起回滚。"""
        try:
            self.session.add(row)
            self.session.flush()
        except IntegrityError as exc:
            name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            duplicate = self.session.get_bind().dialect.name == "sqlite" and str(exc.orig) in {
                "UNIQUE constraint failed: business_review.action_id, business_review.version",
                "UNIQUE constraint failed: business_review.tenant_id, business_review.owner_id, business_review.request_key",
            }
            if duplicate or name in {"business_review_pkey", "uq_review_request"}:
                raise ReviewError(409, "review_conflict", "复盘已更新，请刷新后核对") from exc
            raise

    def clear(self) -> int:
        """仅供注销事务清理本人私有观察和草稿；不改写共享的行动与执行凭证。"""
        return len(
            self.session.execute(
                delete(Row)
                .where(Row.tenant_id == self.actor.tenant_id, Row.owner_id == self.actor.user_id)
                .returning(Row.version)
            ).all()
        )
