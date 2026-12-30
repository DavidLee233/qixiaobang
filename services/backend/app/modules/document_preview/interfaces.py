"""本地解析入口：认证、确认与错误映射；不接受路径、URL或任意来源正文。"""

from typing import Any, Literal
from datetime import datetime
from contextlib import contextmanager
from collections.abc import Iterator
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.commerce.domain import CommerceError
from app.modules.commerce.public import UploadedDocuments
from app.modules.knowledge.domain import KnowledgeError
from app.modules.knowledge.schemas import DocumentEnvelope
from app.modules.workspace.domain import WorkspaceError
from app.providers.common import ProviderError
from app.providers.adapters.document_parser import parse_bytes
from app.providers.adapters.local_pdf import PdfParseError
from app.providers.adapters.local_ocr import OCR_VERSION, OcrParseError, parse_ocr
from .application import Source, preview
from .public import service
from .ocr_jobs import OcrJobs

router = APIRouter(tags=["document-preview"])


class ConfirmedFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: UUID
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def exact_confirmation(cls, value: Any) -> Any:
        if value is not True:
            raise ValueError("请明确确认解析")
        return value


class PreviewInput(ConfirmedFileInput):
    # 显式本地识别是另一条路径；文字解析失败不得自动将文件投入OCR。
    mode: Literal["text", "ocr"] = "text"


class ImportMetadata(ConfirmedFileInput):
    source_version: StrictInt = Field(ge=1, le=1)
    preview_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    title: str = Field(min_length=1, max_length=120, pattern=r"\S")
    scope: Literal["private", "company"]

    @field_validator("title")
    @classmethod
    def valid_title(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("标题不得含空字符")
        value.encode("utf-8")
        return value


class ImportInput(ImportMetadata):
    parser_version: Literal[
        "local-document-v1",
        "local-pdf-pypdf-7.4.2-v1",
        "local-pdf-ocr-ppocr-v1",
        "local-table-v1",
        "local-xlsx-v1",
    ]


class OcrImport(ImportMetadata):
    parser_version: Literal["local-pdf-ocr-ppocr-async-v1", "external-pdf-ocr-async-v1"]


class OcrStart(ConfirmedFileInput):
    previous_job_id: UUID | None = None
    route: Literal["local", "external"] = "local"
    external_authorized: StrictBool = False
    offer_token: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def explicit_route(self) -> "OcrStart":
        """老版本只声明本地处理，外部路径必须明确选择、授权并提交同一份候选。"""
        if (self.route == "external") != self.external_authorized or self.external_authorized != (
            self.offer_token is not None
        ):
            raise ValueError("请核对识别方式与外部授权")
        return self


class OcrChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: Literal[True]
    attempt: StrictInt = Field(ge=1, le=3)

    @field_validator("confirmed", mode="before")
    @classmethod
    def exact_confirmation(cls, value: Any) -> Any:
        if value is not True:
            raise ValueError("请确认本次操作")
        return value


class OcrResume(OcrChange):
    external_authorized: StrictBool = False


class OcrOffer(BaseModel):
    host: str
    token: str = Field(pattern="^[a-f0-9]{64}$")


class OcrBlock(BaseModel):
    locator: str
    content: str


class OcrPreview(BaseModel):
    file_id: UUID
    source_version: Literal[1]
    parser_version: Literal["local-pdf-ocr-ppocr-async-v1", "external-pdf-ocr-async-v1"]
    preview_fingerprint: str
    persisted: Literal[False]
    blocks: list[OcrBlock]


class OcrReceipt(BaseModel):
    route: Literal["local", "external"]
    external_host: str | None
    job_id: UUID
    file_id: UUID
    status: Literal["queued", "running", "ready", "failed", "expired", "cancelled"]
    attempt: int
    completed_pages: int
    total_pages: int
    expires_at: datetime
    reason: str | None
    can_resume: bool
    preview: OcrPreview | None


class OcrState(BaseModel):
    job: OcrReceipt | None
    external_offer: OcrOffer | None = None


class OcrEnvelope(BaseModel):
    data: OcrState


@contextmanager
def _ocr_call(session: Session, actor: Principal) -> Iterator[OcrJobs]:
    """所有状态变更都由请求事务提交；仅透出允许展示的业务错误。"""
    try:
        yield OcrJobs(session, actor)
    except (KnowledgeError, WorkspaceError) as error:
        raise HTTPException(error.status, {"code": error.code, "message": error.message}) from error
    except CommerceError as error:
        raise HTTPException(error.status, {"code": error.code, "message": "请核对原文件状态"}) from error


@router.get("/document-ocr-jobs/{file_id}", response_model=OcrEnvelope, operation_id="getDocumentOcr")
def get_ocr(
    file_id: UUID, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> dict[str, Any]:
    """本人按文件恢复当前页面，查询绝不自动新建或续跑。"""
    with _ocr_call(session, actor) as svc:
        return {"data": svc.state(str(file_id))}


@router.post("/document-ocr-jobs", response_model=OcrEnvelope, operation_id="startDocumentOcr")
def start_ocr(
    body: OcrStart, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> dict[str, Any]:
    with _ocr_call(session, actor) as svc:
        previous = str(body.previous_job_id) if body.previous_job_id else None
        return {
            "data": {
                "job": svc.current(
                    str(body.file_id),
                    create=True,
                    previous=previous,
                    offer_token=body.offer_token,
                    external_authorized=body.external_authorized,
                )
            }
        }


@router.post(
    "/document-ocr-jobs/{job_id}/resume", response_model=OcrEnvelope, operation_id="resumeDocumentOcr"
)
def resume_ocr(
    job_id: UUID, body: OcrResume, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> dict[str, Any]:
    with _ocr_call(session, actor) as svc:
        return {
            "data": {
                "job": svc.change(
                    str(job_id), body.attempt, cancel=False, external_authorized=body.external_authorized
                )
            }
        }


@router.post(
    "/document-ocr-jobs/{job_id}/cancel", response_model=OcrEnvelope, operation_id="cancelDocumentOcr"
)
def cancel_ocr(
    job_id: UUID, body: OcrChange, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> dict[str, Any]:
    with _ocr_call(session, actor) as svc:
        return {"data": {"job": svc.change(str(job_id), body.attempt, cancel=True)}}


@router.post(
    "/document-ocr-jobs/{job_id}/import", response_model=DocumentEnvelope, operation_id="importDocumentOcr"
)
def import_ocr(
    job_id: UUID, body: OcrImport, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> dict[str, Any]:
    with _ocr_call(session, actor) as svc:
        return {
            "data": svc.confirm(
                str(job_id),
                str(body.file_id),
                body.source_version,
                body.parser_version,
                body.preview_fingerprint,
                body.title,
                body.scope,
                body.confirmed,
            )
        }


@router.post(
    "/document-previews/import", response_model=DocumentEnvelope, operation_id="importPreviewedDocument"
)
def import_document(
    body: ImportInput, actor: Principal = Depends(principal), session: Session = Depends(db)
) -> dict[str, Any]:
    """只装配已认证身份/同一事务，错误抛出依赖层使所有写入整体回滚。"""
    try:
        return {
            "data": service(session, actor).confirm(
                str(body.file_id),
                body.source_version,
                body.parser_version,
                body.preview_fingerprint,
                body.title,
                body.scope,
                body.confirmed,
            )
        }
    except (KnowledgeError, WorkspaceError) as error:
        raise HTTPException(error.status, {"code": error.code, "message": error.message}) from error
    except CommerceError as error:
        raise HTTPException(
            error.status, {"code": error.code, "message": "原文件不可用，请核对文件状态"}
        ) from error
    except OcrParseError as error:
        raise _ocr_error(error) from None
    except PdfParseError as error:
        raise _pdf_error(error) from None
    except ProviderError as error:
        raise HTTPException(
            422, {"code": "DOCUMENT_PARSE_REJECTED", "message": "无法完整解析，请核对文件格式与大小"}
        ) from error


def source(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Source:
    return UploadedDocuments(session, actor)


@router.post("/document-previews", operation_id="previewUploadedDocument")
def create(body: PreviewInput, documents: Source = Depends(source)) -> dict[str, Any]:
    try:
        return {
            "data": preview(
                documents,
                str(body.file_id),
                parse_ocr if body.mode == "ocr" else parse_bytes,
                selected_version=OCR_VERSION if body.mode == "ocr" else None,
            )
        }
    except CommerceError as error:
        raise HTTPException(
            error.status, {"code": error.code, "message": "文件不可预览，请核对格式和状态"}
        ) from error
    except OcrParseError as error:
        raise _ocr_error(error) from None
    except PdfParseError as error:
        raise _pdf_error(error) from None
    except ProviderError as error:
        raise HTTPException(
            422, {"code": "DOCUMENT_PARSE_REJECTED", "message": "无法解析该文件，请核对格式、编码和大小"}
        ) from error


def _pdf_error(error: PdfParseError) -> HTTPException:
    """仅映射固定错误码/中文，资源未就绪与繁忙不伪装文件格式错误。"""
    status = 503 if error.reason in {"pdf_busy", "pdf_runtime_unavailable"} else 422
    return HTTPException(status, {"code": error.reason, "message": error.explanation})


def _ocr_error(error: OcrParseError) -> HTTPException:
    """资源未就绪/繁忙区分于文件拒绝；失败不带未确认正文或底层异常。"""
    status = 503 if error.reason in {"ocr_busy", "ocr_runtime_unavailable"} else 422
    return HTTPException(status, {"code": error.reason, "message": error.explanation})
