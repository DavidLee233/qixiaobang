"""独立 HTTP 组合边界：装配端口、认证 DTO 与错误转换，不注册主应用。

部署名单在用例和仓储提升上下文时分别校验，页面隐藏不构成鉴权。所有操作
复用 core.db 请求事务，不捕获后继续提交失败写入；无诊断/执行/连接端点。
"""

from typing import Annotated, Any
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.orm import Session
from app.core import Principal, db, principal
from .application import Capabilities
from .domain import CapabilityError
from .infrastructure import Repository
from .schemas import (
    AccessView,
    AuditView,
    CapabilityView,
    DisableInput,
    Envelope,
    McpCreate,
    McpDraft,
    Page,
    ReviewInput,
    RevisionView,
    SettingInput,
    SettingView,
    SkillCreate,
    SkillDraft,
    VersionInput,
    public_revision,
)

router = APIRouter(tags=["capability-admin"])


def dependency(actor: Principal = Depends(principal), session: Session = Depends(db)) -> Capabilities:
    return Capabilities(Repository(session, actor), actor)


Service = Annotated[Capabilities, Depends(dependency)]
Identifier = Annotated[str, Path(min_length=1, max_length=36)]
Revision = Annotated[int, Path(ge=1)]
PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


def call(action: Any, *args: Any) -> Any:
    try:
        return action(*args)
    except CapabilityError as exc:
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message}) from exc


@router.get("/capabilities/access", response_model=Envelope[AccessView], operation_id="getCapabilityAccess")
def access(service: Service) -> Any:
    return {"data": call(service.access)}


@router.get(
    "/admin/capabilities/audits",
    response_model=Envelope[Page[AuditView]],
    operation_id="listCapabilityAudits",
)
def audits(service: Service, page: PageNumber = 1, page_size: PageSize = 20) -> Any:
    return {"data": call(service.audits, page, page_size)}


def register_collection(kind: str, collection: str, label: str) -> None:
    """两类目录共享一致查询和企业配置契约，写正文仍由专用类型路由处理。

    闭包在模块加载时分别构建，collection 不来自客户端，避免动态字符串绕过
    资源类型校验；operationId 显式区分，便于主代理导出 OpenAPI/Flutter 契约。
    """
    admin = f"/admin/capabilities/{collection}"
    company = f"/company/capabilities/{collection}"

    @router.get(admin, response_model=Envelope[Page[CapabilityView]], operation_id=f"listAdmin{label}")
    def listing(service: Service, page: PageNumber = 1, page_size: PageSize = 20) -> Any:
        return {"data": call(service.list, kind, "platform", page, page_size)}

    @router.get(
        admin + "/{capability_id}", response_model=Envelope[CapabilityView], operation_id=f"getAdmin{label}"
    )
    def details(capability_id: Identifier, service: Service) -> Any:
        return {"data": call(service.details, kind, capability_id)}

    @router.get(
        admin + "/{capability_id}/versions",
        response_model=Envelope[Page[RevisionView]],
        operation_id=f"list{label}Versions",
    )
    def versions(
        capability_id: Identifier, service: Service, page: PageNumber = 1, page_size: PageSize = 20
    ) -> Any:
        result = call(service.versions, kind, capability_id, page, page_size)
        result["items"] = [public_revision(row) for row in result["items"]]
        return {"data": result}

    @router.post(
        admin + "/{capability_id}/disable",
        response_model=Envelope[CapabilityView],
        operation_id=f"disable{label}",
    )
    def disable(capability_id: Identifier, body: DisableInput, service: Service) -> Any:
        return {"data": call(service.disable, kind, capability_id, body.version, body.reason)}

    @router.get(company, response_model=Envelope[Page[CapabilityView]], operation_id=f"listCompany{label}")
    def company_list(service: Service, page: PageNumber = 1, page_size: PageSize = 20) -> Any:
        return {"data": call(service.list, kind, "company", page, page_size)}

    @router.put(
        company + "/{capability_id}",
        response_model=Envelope[SettingView],
        operation_id=f"configureCompany{label}",
    )
    def configure(capability_id: Identifier, body: SettingInput, service: Service) -> Any:
        return {
            "data": call(service.configure, kind, capability_id, body.version, body.enabled, body.revision)
        }

    @router.get(
        f"/capabilities/{collection}",
        response_model=Envelope[Page[CapabilityView]],
        operation_id=f"listAvailable{label}",
    )
    def available(service: Service, page: PageNumber = 1, page_size: PageSize = 20) -> Any:
        return {"data": call(service.list, kind, "member", page, page_size)}


register_collection("skill", "skills", "Skills")
register_collection("mcp", "mcp-services", "McpServices")


@router.post(
    "/admin/capabilities/skills",
    status_code=201,
    response_model=Envelope[CapabilityView],
    operation_id="createCapabilitySkill",
)
def create_skill(body: SkillCreate, service: Service) -> Any:
    return {
        "data": call(
            service.create,
            "skill",
            body.slug,
            body.title,
            body.description,
            {"plain_prompt": body.plain_prompt},
        )
    }


@router.post(
    "/admin/capabilities/mcp-services",
    status_code=201,
    response_model=Envelope[CapabilityView],
    operation_id="registerMcpService",
)
def create_mcp(body: McpCreate, service: Service) -> Any:
    return {
        "data": call(
            service.create,
            "mcp",
            body.slug,
            body.title,
            body.description,
            body.model_dump(include={"connector_key", "tools"}),
        )
    }


@router.post(
    "/admin/capabilities/skills/{capability_id}/versions",
    status_code=201,
    response_model=Envelope[RevisionView],
    operation_id="createCapabilitySkillDraft",
)
def skill_draft(capability_id: Identifier, body: SkillDraft, service: Service) -> Any:
    return {
        "data": public_revision(
            call(service.draft, "skill", capability_id, body.version, {"plain_prompt": body.plain_prompt})
        )
    }


# 微信以 PUT 提交完整草稿，原有客户端仍可 PATCH。两个入口共用同一白名单、
# 平台权限校验与写事务，正文不能包含发布状态。版本为目录的乐观锁，并非路径中的
# 草稿序号；重放旧版本会冲突回滚，不能重写已发布内容或重复追加审计。
@router.put(
    "/admin/capabilities/skills/{capability_id}/versions/{revision}",
    response_model=Envelope[RevisionView],
    operation_id="replaceCapabilitySkillDraft",
)
@router.patch(
    "/admin/capabilities/skills/{capability_id}/versions/{revision}",
    response_model=Envelope[RevisionView],
    operation_id="editCapabilitySkillDraft",
)
def edit_skill(capability_id: Identifier, revision: Revision, body: SkillDraft, service: Service) -> Any:
    return {
        "data": public_revision(
            call(
                service.draft,
                "skill",
                capability_id,
                body.version,
                {"plain_prompt": body.plain_prompt},
                revision,
            )
        )
    }


@router.post(
    "/admin/capabilities/mcp-services/{capability_id}/versions",
    status_code=201,
    response_model=Envelope[RevisionView],
    operation_id="createMcpServiceDraft",
)
def mcp_draft(capability_id: Identifier, body: McpDraft, service: Service) -> Any:
    return {
        "data": public_revision(
            call(service.draft, "mcp", capability_id, body.version, body.model_dump(exclude={"version"}))
        )
    }


# 与技能草稿相同的兼容入口。连接器和只读工具列表作为整体替换，仅允许草稿态；
# 服务层仍校验对象架构、版本与操作者。不会提交审核、加载连接器或发起外部请求。
@router.put(
    "/admin/capabilities/mcp-services/{capability_id}/versions/{revision}",
    response_model=Envelope[RevisionView],
    operation_id="replaceMcpServiceDraft",
)
@router.patch(
    "/admin/capabilities/mcp-services/{capability_id}/versions/{revision}",
    response_model=Envelope[RevisionView],
    operation_id="editMcpServiceDraft",
)
def edit_mcp(capability_id: Identifier, revision: Revision, body: McpDraft, service: Service) -> Any:
    return {
        "data": public_revision(
            call(
                service.draft,
                "mcp",
                capability_id,
                body.version,
                body.model_dump(exclude={"version"}),
                revision,
            )
        )
    }


@router.post(
    "/admin/capabilities/skills/{capability_id}/versions/{revision}/publish",
    response_model=Envelope[CapabilityView],
    operation_id="publishCapabilitySkill",
)
def publish_skill(capability_id: Identifier, revision: Revision, body: VersionInput, service: Service) -> Any:
    return {"data": call(service.publish, "skill", capability_id, revision, body.version)}


@router.post(
    "/admin/capabilities/mcp-services/{capability_id}/versions/{revision}/submit",
    response_model=Envelope[CapabilityView],
    operation_id="submitMcpServiceReview",
)
def submit_mcp(capability_id: Identifier, revision: Revision, body: VersionInput, service: Service) -> Any:
    return {"data": call(service.submit, capability_id, revision, body.version)}


@router.post(
    "/admin/capabilities/mcp-services/{capability_id}/versions/{revision}/review",
    response_model=Envelope[CapabilityView],
    operation_id="reviewMcpService",
)
def review_mcp(capability_id: Identifier, revision: Revision, body: ReviewInput, service: Service) -> Any:
    return {"data": call(service.review, capability_id, revision, body.version, body.decision, body.reason)}
