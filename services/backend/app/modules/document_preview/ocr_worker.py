"""长扫描件单页执行器。领取与回写是两个独立事务，CPU 阶段不占连接和业务锁。"""

from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy.orm import Session
from app.core import Principal
from app.identity import maintenance_subjects
from app.operations import context
from app.modules.commerce.domain import CommerceError
from app.modules.workspace.domain import WorkspaceError
from app.modules.knowledge.domain import KnowledgeError
from app.providers.adapters.local_document import LocalBlock
from app.providers.adapters.local_ocr import OcrParseError, parse_ocr_page, render_ocr_page
from app.providers.adapters.external_ocr import EXTERNAL_OCR_VERSION, recognize_page
from app.providers.common import ProviderError
from app.modules.evidence_admin.public import CallDenied, metered_call
from .ocr_route import Recipient, recipient
from .models import OcrJob
from .ocr_domain import LEASE_SECONDS, append_page, aware
from .ocr_jobs import OcrJobs, stop, checksum, utcnow
from .ocr_repository import JobRepository

Factory = Callable[[], Session]
Parser = Callable[[bytes, str, int], tuple[int, tuple[LocalBlock, ...]]]


def _load(svc: OcrJobs, identifier: str, lease: str | None) -> tuple[OcrJob, bytes] | None:
    """以当前授权和磁盘字节重新读取任务。旧 worker 和重复派发不能覆盖后来的一次处理。"""
    existing = svc.repo.job(identifier)
    if not existing or existing.status not in ("queued", "running") or (lease and existing.lease != lease):
        return None
    try:
        permission = svc.authorize()
        data = svc.source(existing.file_id)
    except (WorkspaceError, KnowledgeError, CommerceError) as exc:
        # 文件不可读时保守地失效，不能继续展示先前识别结果。只操作本次任务。
        job = svc.repo.job(identifier, lock=True)
        if (
            job
            and job.status in ("queued", "running")
            and (
                job.lease == lease
                or (lease is None and job.lease_until and aware(job.lease_until) <= svc.clock())
            )
        ):
            reason = (
                "ocr_source_changed"
                if isinstance(exc, CommerceError) or exc.code == "ocr_invalid"
                else "ocr_access_revoked"
            )
            stop(job, "cancelled", reason, svc.clock())
        return None
    job = svc.repo.job(identifier, lock=True)
    if not job or (lease and job.lease != lease):
        return None
    svc.validate(job, permission, data)
    if job.lease != lease or job.status != ("running" if lease else "queued"):
        return None
    return job, data


def _recipient(session: Session, actor: Principal, job: OcrJob) -> Recipient | None:
    """不把最新发布的目标套在旧任务上，即使服务域名相同也须匹配原授权。"""
    target = recipient(session, actor, job.file_id, job.permission)
    if target and target.token == job.route_stamp and target.host == job.external_host:
        return target
    return None


def _external_page(
    factory: Factory,
    actor: Principal,
    job_id: str,
    lease: str,
    clock: Callable[[], datetime],
    target: Recipient,
    data: bytes,
    page: int,
    attempt: int,
    expected: int,
) -> tuple[int, tuple[LocalBlock, ...]]:
    """渲染和网络都不持有业务锁。在二者之间重验身份、原件和授权，提交平台许可。

    第一次尝试占步骤 1–32；仅用户显式恢复能取得新一组步骤号。崩溃、超时等
    情况保留已发许可，普通队列重投不能自动重发同一步。已发请求无法远程召回。
    """
    total, png = render_ocr_page(data, page)
    if expected not in (0, total):
        raise OcrParseError("ocr_invalid")
    key = target.credential()

    def authorize(session: Session) -> None:
        context(session, actor)
        current = _load(OcrJobs(session, actor, clock), job_id, lease)
        if not current:
            raise CallDenied("external_sources_preflight_failed")
        job, _ = current
        if (
            job.attempt != attempt
            or job.completed_pages + 1 != page
            or job.total_pages != expected
            or _recipient(session, actor, job) != target
        ):
            raise CallDenied("external_sources_preflight_failed")

    with metered_call(
        factory,
        authorize,
        "ocr",
        job_id,
        "ocr",
        32 * (attempt - 1) + page,
        target.route,
        ocr_tenant=actor.tenant_id,
    ):
        return total, recognize_page(target.host, key, target.route.timeout, page, png)


def process_one(
    factory: Factory,
    actor: Principal,
    job_id: str,
    *,
    parser: Parser = parse_ocr_page,
    clock: Callable[[], datetime] = utcnow,
) -> bool:
    """处理一页。返回值仅表示已领取，不把失败、撤销或丢失租约算成识别成功。"""
    with factory() as session, session.begin():
        context(session, actor)
        claimed = _load(OcrJobs(session, actor, clock), job_id, None)
        if not claimed:
            return False
        job, data = claimed
        now, lease = clock(), str(uuid4())
        page = job.completed_pages + 1
        attempt, expected = job.attempt, job.total_pages
        target = None
        if job.parser_version == EXTERNAL_OCR_VERSION:
            target = _recipient(session, actor, job)
            if not target:
                stop(job, "failed", "ocr_route_changed", now)
                return True
        job.status, job.lease, job.updated_at = "running", lease, now
        job.lease_until = now + timedelta(seconds=LEASE_SECONDS)

    # 崩溃或硬超时会留下运行租约。下一次扫描只置为可见中断，不静默重算。
    reason = None
    try:
        if target:
            total, blocks = _external_page(
                factory, actor, job_id, lease, clock, target, data, page, attempt, expected
            )
        else:
            total, blocks = parser(data, "application/pdf", page)
    except OcrParseError as exc:
        reason = exc.reason
    except CallDenied as exc:
        reason = {
            "external_sources_budget_exhausted": "ocr_budget_exhausted",
            "external_sources_busy": "ocr_busy",
            "external_sources_preflight_failed": "ocr_route_changed",
        }.get(exc.code, "ocr_interrupted")
    except ProviderError:
        reason = "ocr_service_unavailable" if target else "ocr_interrupted"
    except Exception:
        # 未知解析器异常可能包含用户原文和路径，绝不写入任务或队列日志。
        reason = "ocr_interrupted"
    finally:
        del data, claimed

    with factory() as session, session.begin():
        context(session, actor)
        current = _load(OcrJobs(session, actor, clock), job_id, lease)
        if not current:
            return True
        job, _ = current
        now = clock()
        # 已经授权提交的请求可能晚于停用返回；仍保留计量，但不再接受该页。
        if target and _recipient(session, actor, job) != target:
            stop(job, "failed", "ocr_route_changed", now)
        elif reason:
            stop(job, "failed", reason, now)
        elif job.completed_pages + 1 != page:
            stop(job, "failed", "ocr_invalid", now)
        else:
            try:
                rows = append_page(job.blocks, job.completed_pages, job.total_pages, total, blocks)
            except OcrParseError as exc:
                stop(job, "failed", exc.reason, now)
            else:
                # 正文、完成页码与校验值只在同一次提交生效，失败不会跳页。
                job.blocks, job.completed_pages, job.total_pages = rows, page, total
                job.checkpoint = checksum(job)
                job.lease = job.lease_until = None
                job.status, job.updated_at = ("ready" if page == total else "queued"), now
    return True


def process_batch(factory: Factory) -> dict[str, int]:
    """全局只领取最早等待的一页，各主体查询分别建立 RLS 上下文，不常驻连接。

    轮次内只比较时间和任务编号，不读取其他主体正文。多 worker 同时选中也必须
    通过任务锁再次核验。每页归队后时间更新，避免长文件占满连续轮次。
    """
    selected: tuple[datetime, str, Principal] | None = None
    offset, now = 0, utcnow()
    while True:
        with factory() as session:
            actors = maintenance_subjects(session, offset)
        for actor in actors:
            with factory() as session, session.begin():
                context(session, actor)
                row = JobRepository(session, actor).pending(now)
                if row and (selected is None or row < selected[:2]):
                    selected = (*row, actor)
        if len(actors) < 100:
            break
        offset += 100
    return {"claimed": int(bool(selected and process_one(factory, selected[2], selected[1])))}
