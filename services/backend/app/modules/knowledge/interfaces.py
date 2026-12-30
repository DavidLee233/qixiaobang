"""知识库 HTTP 组合根：依赖认证与请求事务，只装配 DTO/用例并转换安全错误。

主程序需要显式注册 router；本文件没有启动建表或隐式接通生成的副作用。
错误必须抛出依赖层，使写入、历史版本和块传播能够同事务回滚。
"""

from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from app.modules.workspace.domain import WorkspaceError
from .application import Knowledge
from .configuration import local_retrieval
from .domain import KnowledgeError
from .infrastructure import Repository
from .schemas import (
    CreateDocument,
    DeletedEnvelope,
    DocumentEnvelope,
    DocumentsEnvelope,
    EditDocument,
    RevisionsEnvelope,
    SearchEnvelope,
    SearchInput,
    VersionInput,
)

router = APIRouter(prefix="/knowledge-documents", tags=["knowledge"])


def service(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Knowledge:
    return Knowledge(
        Repository(session, actor),
        actor.role,
        retrieval=call(local_retrieval),
        subject=(actor.tenant_id, actor.user_id),
    )


Service = Annotated[Knowledge, Depends(service)]


def call(action: Any, *args: Any) -> Any:
    try:
        return action(*args)
    except (KnowledgeError, WorkspaceError) as error:
        raise HTTPException(error.status, {"code": error.code, "message": error.message}) from error


@router.post("", status_code=201, response_model=DocumentEnvelope, operation_id="createKnowledgeDocument")
def create(body: CreateDocument, knowledge: Service) -> Any:
    return {"data": call(knowledge.create, body.title, body.content, body.kind, body.scope, body.confirmed)}


@router.get("", response_model=DocumentsEnvelope, operation_id="listKnowledgeDocuments")
def documents(
    knowledge: Service,
    scope: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> Any:
    return {"data": call(knowledge.list_documents, scope, page, page_size)}


# 静态 search 在动态 ID 前注册，避免再次发生旧接口/路径优先级冲突。
@router.post("/search", response_model=SearchEnvelope, operation_id="searchKnowledgeDocuments")
def search(body: SearchInput, knowledge: Service) -> Any:
    return {"data": call(knowledge.retrieve, body.query, body.limit)}


@router.get("/{document_id}", response_model=DocumentEnvelope, operation_id="getKnowledgeDocument")
def get(document_id: str, knowledge: Service) -> Any:
    return {"data": call(knowledge.get, document_id)}


@router.patch("/{document_id}", response_model=DocumentEnvelope, operation_id="editKnowledgeDocument")
def edit(document_id: str, body: EditDocument, knowledge: Service) -> Any:
    return {
        "data": call(
            knowledge.edit, document_id, body.version, body.title, body.content, body.kind, body.confirmed
        )
    }


@router.get("/{document_id}/versions", response_model=RevisionsEnvelope, operation_id="listKnowledgeVersions")
def versions(
    document_id: str, knowledge: Service, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)
) -> Any:
    return {"data": call(knowledge.revisions, document_id, page, page_size)}


@router.post(
    "/{document_id}/deactivate", response_model=DocumentEnvelope, operation_id="deactivateKnowledgeDocument"
)
def deactivate(document_id: str, body: VersionInput, knowledge: Service) -> Any:
    return {"data": call(knowledge.deactivate, document_id, body.version)}


@router.delete("/{document_id}", response_model=DeletedEnvelope, operation_id="deleteKnowledgeDocument")
def delete(document_id: str, knowledge: Service, version: int = Query(..., ge=1)) -> Any:
    return {"data": call(knowledge.delete, document_id, version)}
