"""长扫描件应用服务：只有本人可发起、查看或处置；确认入库单独授权。

HTTP 与后台处理共用授权代次、源文件和完整性检查。事务提交权在上层，
这里不启动子进程、不调用厂商；短事务中的文件读取仅限原有受控下载端口。
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4
from sqlalchemy.orm import Session

from app.core import Principal
from app.identity import processing_identity_active
from app.modules.commerce.public import UploadedDocuments
from app.modules.knowledge.domain import KnowledgeError, require
from app.modules.workspace.public import ChatAccess
from app.providers.adapters.local_ocr import LONG_OCR_VERSION
from app.providers.adapters.external_ocr import EXTERNAL_OCR_VERSION
from .ocr_route import recipient
from .models import OcrJob
from .ocr_domain import (
    MAX_ATTEMPTS,
    MAX_DRAFTS,
    RECOVERABLE,
    LIFETIME_HOURS,
    aware,
    checkpoint,
    complete_preview,
)
from .ocr_repository import JobRepository
from .public import service


def utcnow() -> datetime:
    return datetime.now(UTC)


def can_resume(job: OcrJob) -> bool:
    return job.status == "failed" and job.attempt < MAX_ATTEMPTS and job.reason in RECOVERABLE


def stop(job: OcrJob, status: str, reason: str, now: datetime) -> None:
    """可恢复故障只保留完整页。主动撤销、到期或不可恢复时同步抹去临时内容。"""
    job.status, job.reason, job.updated_at = status, reason, now
    job.lease = job.lease_until = None
    if not can_resume(job):
        job.blocks, job.completed_pages = [], 0
        job.checkpoint = job.source_digest = job.permission = ""


def checksum(job: OcrJob) -> str:
    # 旧本地检查点保持字节兼容；外部页不得在修改收件人后拼入同一预览。
    identity = job.parser_version
    if job.external_host or job.route_stamp:
        identity += f":{job.external_host}:{job.route_stamp}"
    return checkpoint(job.source_digest, identity, job.total_pages, job.completed_pages, job.blocks)


def receipt(job: OcrJob) -> dict[str, Any]:
    """白名单回执：未完整的页、内部租约、授权代次与原文摘要不离开服务。"""
    return {
        "job_id": job.job_id,
        "route": "external" if job.parser_version == EXTERNAL_OCR_VERSION else "local",
        "external_host": job.external_host,
        "file_id": job.file_id,
        "status": job.status,
        "attempt": job.attempt,
        "completed_pages": job.completed_pages,
        "total_pages": job.total_pages,
        "expires_at": aware(job.expires_at),
        "reason": job.reason,
        "can_resume": can_resume(job),
        "preview": complete_preview(job.file_id, job.blocks, job.parser_version)
        if job.status == "ready"
        else None,
    }


class OcrJobs:
    def __init__(self, session: Session, actor: Principal, clock: Callable[[], datetime] = utcnow):
        self.session, self.actor, self.clock = session, actor, clock
        self.repo = JobRepository(session, actor)
        self.imports = service(session, actor)

    def authorize(self) -> str:
        """先锁个人工作区；取回未确认正文也属于继续处理，必须重验当前授权。"""
        access = ChatAccess(self.session, self.actor)
        access.writable()
        require(processing_identity_active(self.session, self.actor), 403, "ocr_access_revoked", "账号不可用")
        return sha256(access.processing_stamp().encode()).hexdigest()

    def source(self, file_id: str) -> bytes:
        ref, data = self.imports.source.read(file_id)
        require(
            ref.media_type == "application/pdf" and data.startswith(b"%PDF-") and ref.version == 1,
            422,
            "ocr_invalid",
            "请选择已上传的扫描件 PDF",
        )
        return data

    def lookup(self, identifier: str, *, lock: bool = False) -> OcrJob:
        job = self.repo.job(identifier, lock=lock)
        if job is None:
            raise KnowledgeError(404, "ocr_job_missing", "未找到任务，请返回文件列表刷新")
        return job

    def validate(self, job: OcrJob, permission: str, data: bytes) -> None:
        """在任务锁内验证快照；先检查过期，过期租约只允许用户明确恢复。"""
        now = self.clock()
        if job.status in ("cancelled", "expired"):
            return
        if aware(job.expires_at) <= now:
            stop(job, "expired", "ocr_expired", now)
        elif job.status == "failed" and not can_resume(job):
            return
        elif job.permission != permission:
            stop(job, "cancelled", "ocr_access_revoked", now)
        elif job.source_digest != sha256(data).hexdigest():
            stop(job, "cancelled", "ocr_source_changed", now)
        elif (
            job.parser_version not in (LONG_OCR_VERSION, EXTERNAL_OCR_VERSION)
            or (job.parser_version == EXTERNAL_OCR_VERSION and not (job.external_host and job.route_stamp))
            or (job.parser_version == LONG_OCR_VERSION and (job.external_host or job.route_stamp))
            or job.checkpoint != checksum(job)
        ):
            stop(job, "failed", "ocr_invalid", now)
        elif job.status == "running" and job.lease_until and aware(job.lease_until) <= now:
            stop(job, "failed", "ocr_interrupted", now)

    def state(self, file_id: str) -> dict[str, Any]:
        """先核对本人文件和处理权限；仅在此查询附加无密钥的候选，不自动派发。"""
        job = self.current(file_id)
        permission = sha256(ChatAccess(self.session, self.actor).processing_stamp().encode()).hexdigest()
        target = recipient(self.session, self.actor, file_id, permission)
        return {
            "job": job,
            "external_offer": {"host": target.host, "token": target.token} if target else None,
        }

    def current(
        self,
        file_id: str,
        *,
        create: bool = False,
        previous: str | None = None,
        offer_token: str | None = None,
        external_authorized: bool = False,
    ) -> dict[str, Any] | None:
        """按文件幂等，不因重复点击、丢失回执、旧客户端重放而覆盖新任务。"""
        permission = self.authorize()
        require(
            (offer_token is not None) == (external_authorized is True)
            and (not external_authorized or create),
            422,
            "ocr_authorization_required",
            "请明确确认外部识别",
        )
        target = recipient(self.session, self.actor, file_id, permission) if external_authorized else None
        if external_authorized:
            require(
                target is not None and target.token == offer_token,
                409,
                "ocr_route_changed",
                "识别服务已变化，请刷新后重新确认",
            )
        existing = self.repo.file(file_id)
        if not create and (
            not existing
            or existing.status in ("expired", "cancelled")
            or aware(existing.expires_at) <= self.clock()
            or (existing.status == "failed" and not can_resume(existing))
        ):
            # 用户只是查看入口、尚未授权或草稿已经失效：不读原件分片，不能再次解析。
            ref = UploadedDocuments(self.session, self.actor).describe(file_id)
            require(ref.media_type == "application/pdf", 422, "ocr_invalid", "请选择扫描件 PDF")
            if not existing:
                return None
            job = self.lookup(existing.job_id, lock=True)
            if job.status not in ("expired", "cancelled") and aware(job.expires_at) <= self.clock():
                stop(job, "expired", "ocr_expired", self.clock())
            return receipt(job)
        data = self.source(file_id)
        if existing:
            job = self.lookup(existing.job_id, lock=True)
            self.validate(job, permission, data)
            if not create or job.status in ("queued", "running", "ready") or can_resume(job):
                require(
                    not create or job.route_stamp == offer_token,
                    409,
                    "ocr_job_conflict",
                    "已有其他识别任务，请先核对",
                )
                return receipt(job)
            require(previous == job.job_id, 409, "ocr_job_conflict", "需要重新确认启动识别")
        else:
            require(previous is None, 409, "ocr_job_conflict", "文件任务已变化，请刷新")
            job = OcrJob(file_id=file_id, owner_id=self.actor.user_id, tenant_id=self.actor.tenant_id)
        now = self.clock()
        require(
            self.repo.count(now, file_id) < MAX_DRAFTS,
            429,
            "ocr_user_limit",
            "最多保留三份识别草稿，请先清理",
        )
        job.job_id, job.status, job.attempt = str(uuid4()), "queued", 1
        job.reason = job.lease = job.lease_until = None
        job.updated_at, job.expires_at = now, now + timedelta(hours=LIFETIME_HOURS)
        job.external_host, job.route_stamp = (target.host, target.token) if target else (None, None)
        job.parser_version, job.permission, job.source_digest = (
            EXTERNAL_OCR_VERSION if target else LONG_OCR_VERSION,
            permission,
            sha256(data).hexdigest(),
        )
        job.completed_pages = job.total_pages = 0
        job.blocks = []
        job.checkpoint = checksum(job)
        self.repo.save(job)
        return receipt(job)

    def change(
        self, identifier: str, attempt: int, *, cancel: bool, external_authorized: bool = False
    ) -> dict[str, Any]:
        """取消无需读取文件字节；恢复受尝试号保护，延迟重放不会再次消耗次数。"""
        permission = self.authorize()
        data = b"" if cancel else self.source(self.lookup(identifier).file_id)
        job = self.lookup(identifier, lock=True)
        now = self.clock()
        if cancel:
            require(job.attempt == attempt, 409, "ocr_job_conflict", "任务进度已变化，请刷新")
            if job.status not in ("cancelled", "expired"):
                stop(job, "cancelled", "ocr_cancelled", now)
        else:
            self.validate(job, permission, data)
            # 恢复可能再次计费。旧客户端只发 confirmed，不能据此重新发送外部页。
            external = job.parser_version == EXTERNAL_OCR_VERSION
            require(
                external == (external_authorized is True),
                422,
                "ocr_authorization_required",
                "请确认本次识别方式",
            )
            if external:
                target = recipient(self.session, self.actor, job.file_id, permission)
                require(
                    target is not None
                    and target.token == job.route_stamp
                    and target.host == job.external_host,
                    409,
                    "ocr_route_changed",
                    "识别服务已变化，请取消旧任务再重新确认",
                )
            if job.attempt == attempt + 1:
                return receipt(job)
            require(
                job.attempt == attempt and can_resume(job),
                409,
                "ocr_job_conflict",
                "当前任务不能继续，请刷新",
            )
            job.attempt += 1
            job.status, job.reason, job.updated_at = "queued", None, now
        self.repo.save(job)
        return receipt(job)

    def confirm(
        self,
        identifier: str,
        file_id: str,
        source_version: int,
        parser_version: str,
        preview_fingerprint: str,
        title: str,
        scope: str,
        confirmed: bool,
    ) -> dict[str, Any]:
        """仅采用完整服务端结果。锁顺序为个人、共享知识、文件账户、任务。

        仍需有效源文件、本人同意与范围权限；不重跑耗时 OCR，不接受客户端正文。
        """
        permission = self.authorize()
        self.imports.knowledge.writable(scope)
        data = self.source(file_id)
        job = self.lookup(identifier, lock=True)
        require(file_id == job.file_id, 409, "ocr_job_conflict", "所选文件与任务不符")
        self.validate(job, permission, data)
        require(
            job.status == "ready" and job.total_pages == job.completed_pages > 0,
            409,
            "ocr_job_not_ready",
            "完整预览不可用，请重新检查任务",
        )
        return self.imports.commit_verified(
            complete_preview(file_id, job.blocks, job.parser_version),
            file_id,
            source_version,
            parser_version,
            preview_fingerprint,
            title,
            scope,
            confirmed,
        )
