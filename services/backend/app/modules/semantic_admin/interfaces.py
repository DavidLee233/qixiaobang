"""仅平台运营可读写语义配置；不提供即时测试、出站或 Key 读取 API。"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core import Principal, db, principal
from app.modules.task_execution.domain import ExecutionError

from . import application
from .schemas import ConfigurationInput, Purpose

router = APIRouter(tags=["platform-semantic-admin"])
MESSAGES = {
    "PLATFORM_ADMIN_REQUIRED": "仅平台运营管理员可管理语义能力",
    "SEMANTIC_PURPOSE_UNSUPPORTED": "不支持此语义用途",
    "SEMANTIC_PROTOCOL_MISMATCH": "协议与当前语义用途不匹配",
    "SEMANTIC_ENDPOINT_NOT_ALLOWED": "请使用部署允许名单中的可信 HTTPS 接入地址",
    "SEMANTIC_VERSION_CONFLICT": "配置已变更，请刷新后重新确认",
    "SEMANTIC_KEY_REENTRY_REQUIRED": "更改接入地址或协议时，请重输对应密钥或清除旧密钥",
    "SEMANTIC_VAULT_UNAVAILABLE": "服务端密钥存储未就绪，请联系部署管理员",
    "SEMANTIC_KEY_REQUIRED": "启用配置前请先填写密钥",
}


def operator(actor: Principal = Depends(principal)) -> Principal:
    try:
        application.require_operator(actor.user_id)
    except ExecutionError as exc:
        raise mapped(exc) from None
    return actor


def mapped(exc: ExecutionError) -> HTTPException:
    return HTTPException(
        exc.status, {"code": exc.code, "message": MESSAGES.get(exc.code, "语义配置暂不可用")}
    )


@router.get("/admin/semantic/configurations/{purpose}")
def get_configuration(
    purpose: Purpose, actor: Principal = Depends(operator), session: Session = Depends(db)
) -> dict[str, Any]:
    try:
        return {"data": application.read(session, actor.user_id, purpose)}
    except ExecutionError as exc:
        raise mapped(exc) from None


@router.put("/admin/semantic/configurations/{purpose}")
def put_configuration(
    purpose: Purpose,
    values: ConfigurationInput,
    actor: Principal = Depends(operator),
    session: Session = Depends(db),
) -> dict[str, Any]:
    try:
        return {"data": application.save(session, actor.user_id, purpose, values)}
    except ExecutionError as exc:
        raise mapped(exc) from None
