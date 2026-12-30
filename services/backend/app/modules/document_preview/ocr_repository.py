"""任务数据端口。所有读写始终带企业和本人双重条件，事务由外层请求或 worker 持有。"""

from datetime import datetime
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core import Principal
from .models import OcrJob


class JobRepository:
    def __init__(self, session: Session, actor: Principal):
        self.db = session
        self.scope = (OcrJob.tenant_id == actor.tenant_id, OcrJob.owner_id == actor.user_id)

    def file(self, file_id: str) -> OcrJob | None:
        return self.db.scalar(select(OcrJob).where(*self.scope, OcrJob.file_id == file_id))

    def job(self, identifier: str, *, lock: bool = False) -> OcrJob | None:
        """先取定位，按个人→可选共享→文件账户→任务锁顺序复查，避免与删源互等。"""
        query = select(OcrJob).where(*self.scope, OcrJob.job_id == identifier)
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self.db.scalar(query)

    def count(self, now: datetime, file_id: str) -> int:
        return int(
            self.db.scalar(
                select(func.count())
                .select_from(OcrJob)
                .where(
                    *self.scope,
                    OcrJob.file_id != file_id,
                    OcrJob.expires_at > now,
                    OcrJob.status.not_in(("cancelled", "expired")),
                )
            )
            or 0
        )

    def save(self, job: OcrJob) -> None:
        self.db.add(job)
        self.db.flush()

    def pending(self, now: datetime) -> tuple[datetime, str] | None:
        """一次只找一个待处理页，最近处理过的文件排到同一主体其他文件之后。"""
        row = self.db.execute(
            select(OcrJob.updated_at, OcrJob.job_id)
            .where(
                *self.scope,
                OcrJob.expires_at > now,
                or_(OcrJob.status == "queued", and_(OcrJob.status == "running", OcrJob.lease_until <= now)),
            )
            .order_by(OcrJob.updated_at, OcrJob.file_id)
            .limit(1)
        ).first()
        return (row[0], row[1]) if row else None

    def expire(self, now: datetime, *, revoked: bool = False) -> None:
        """无需加载正文，定时清除未打开过的过期结果。取消和过期后仅保留任务元数据。"""
        query = update(OcrJob).where(*self.scope, OcrJob.status.not_in(("cancelled", "expired")))
        if not revoked:
            query = query.where(OcrJob.expires_at <= now)
        self.db.execute(
            query.values(
                status="cancelled" if revoked else "expired",
                reason="ocr_access_revoked" if revoked else "ocr_expired",
                checkpoint="",
                permission="",
                source_digest="",
                blocks=[],
                completed_pages=0,
                updated_at=now,
                lease=None,
                lease_until=None,
            ).execution_options(synchronize_session=False)
        )
