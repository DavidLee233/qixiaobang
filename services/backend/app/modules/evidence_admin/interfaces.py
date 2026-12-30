"""平台专用 HTTP 边界。请求内复用同一身份与数据库事务，失败对外只给固定提示。"""

from typing import Annotated, Callable, TypeVar
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.task_execution.domain import ExecutionError
from . import application
from .schemas import Kind, DraftInput, Confirmation, Revision, ConfigurationResponse, ProbeResponse

router = APIRouter(prefix="/admin/evidence/configurations", tags=["platform-evidence-admin"])
_MESSAGES = {
    "EVIDENCE_PROVIDER_INVALID": "供应商或接收地址已变化，请刷新后重新选择并核对凭据",
    "PLATFORM_ADMIN_REQUIRED": "仅平台运营管理员可管理外部资料服务",
    "EVIDENCE_VERSION_CONFLICT": "配置已变化，请刷新后重新确认",
    "EVIDENCE_KEY_REQUIRED": "请先配置对应的密钥或检查部署文件",
    "EVIDENCE_KEY_CLEAR_REQUIRED": "切换凭据来源前请明确清除草稿密钥",
    "EVIDENCE_VAULT_UNAVAILABLE": "密钥存储不可用，请联系部署管理员",
    "EVIDENCE_HOSTS_INVALID": "请检查部署允许的网页、上传或结果域名",
    "EVIDENCE_CONFIG_INVALID": "配置与服务类型不匹配，请核对参数",
    "EVIDENCE_DRAFT_REQUIRED": "请先保存草稿",
    "EVIDENCE_PROBE_FAILED": "离线样例检查未通过，请核对服务配置",
}
T = TypeVar("T")


def _call(operation: Callable[[], T]) -> T:
    try:
        return operation()
    except ExecutionError as exc:
        raise HTTPException(
            exc.status, {"code": exc.code, "message": _MESSAGES.get(exc.code, "服务配置暂不可用")}
        ) from None


def operator(actor: Principal = Depends(principal)) -> Principal:
    _call(lambda: application.require_operator(actor.user_id))
    return actor


Actor = Annotated[Principal, Depends(operator)]
Database = Annotated[Session, Depends(db)]


@router.get("/{kind}", operation_id="getEvidenceConfiguration")
def read(kind: Kind, actor: Actor, session: Database) -> ConfigurationResponse:
    return ConfigurationResponse(data=_call(lambda: application.read(session, actor.user_id, kind)))


@router.put("/{kind}", operation_id="saveEvidenceDraft")
def save(kind: Kind, values: DraftInput, actor: Actor, session: Database) -> ConfigurationResponse:
    return ConfigurationResponse(data=_call(lambda: application.save(session, actor.user_id, kind, values)))


@router.post("/{kind}/publish", operation_id="publishEvidenceConfiguration")
def publish(kind: Kind, values: Confirmation, actor: Actor, session: Database) -> ConfigurationResponse:
    return ConfigurationResponse(
        data=_call(lambda: application.switch(session, actor.user_id, kind, values.version, "publish"))
    )


@router.post("/{kind}/disable", operation_id="disableEvidenceConfiguration")
def disable(kind: Kind, values: Confirmation, actor: Actor, session: Database) -> ConfigurationResponse:
    return ConfigurationResponse(
        data=_call(lambda: application.switch(session, actor.user_id, kind, values.version, "disable"))
    )


@router.post("/{kind}/probe", operation_id="probeEvidenceDraft")
def probe(kind: Kind, values: Revision, actor: Actor, session: Database) -> ProbeResponse:
    return ProbeResponse(data=_call(lambda: application.probe(session, actor.user_id, kind, values.version)))
