"""控制面用例：身份与业务状态先校验，再在聚合锁内校验并发版本和写审计。

平台运营名单与企业 admin 完全独立；平台身份不隐含其它企业管理身份。
所有写入由外部请求事务提交，失败整体回滚。version 是乐观并发令牌，过期重试
返回 409；没有无条件重投写操作，也不把重复请求偷偷当作新版本。
"""

from app.core import Principal
from .domain import require, text, validate_content
from .ports import Row, Store


class Capabilities:
    def __init__(self, store: Store, actor: Principal):
        self.store, self.actor = store, actor

    def platform(self) -> None:
        require(self.store.platform_allowed(), 403, "PLATFORM_ADMIN_REQUIRED", "仅平台运营管理员可操作")

    def company(self) -> None:
        require(self.actor.role == "admin", 403, "COMPANY_ADMIN_REQUIRED", "仅本企业管理员可操作")

    def access(self) -> Row:
        return {
            "is_platform_admin": self.store.platform_allowed(),
            "is_company_admin": self.actor.role == "admin",
            "mcp_execution_enabled": False,
        }

    def list(self, kind: str, scope: str, page: int, page_size: int) -> Row:
        require(
            kind in {"skill", "mcp"} and scope in {"platform", "company", "member"},
            422,
            "capability_invalid",
            "目录范围无效",
        )
        require(page >= 1 and 1 <= page_size <= 100, 422, "capability_invalid", "分页范围无效")
        if scope == "platform":
            self.platform()
        elif scope == "company":
            self.company()
        return self.store.catalog(
            kind, page, page_size, platform=scope == "platform", company=scope == "company"
        )

    def details(self, kind: str, capability_id: str) -> Row:
        self.platform()
        return self.store.get(kind, capability_id, platform=True)

    def versions(self, kind: str, capability_id: str, page: int, page_size: int) -> Row:
        self.details(kind, capability_id)
        require(page >= 1 and 1 <= page_size <= 100, 422, "capability_invalid", "分页范围无效")
        return self.store.versions(capability_id, page, page_size)

    def create(self, kind: str, slug: str, title: str, description: str, content: Row) -> Row:
        self.platform()
        import re

        require(
            re.fullmatch(r"[a-z][a-z0-9_-]{0,99}", slug) is not None,
            422,
            "capability_invalid",
            "目录标识不符合要求",
        )
        return self.store.create(
            kind,
            slug,
            text(title, 200, "名称"),
            text(description, 2000, "说明"),
            validate_content(kind, content),
        )

    def locked(self, kind: str, capability_id: str, version: int) -> Row:
        self.platform()
        self.store.lock(capability_id)
        row = self.store.get(kind, capability_id, platform=True)
        require(row["version"] == version, 409, "capability_version_conflict", "目录已变化，请刷新后重试")
        return row

    def draft(
        self, kind: str, capability_id: str, version: int, content: Row, revision: int | None = None
    ) -> Row:
        self.locked(kind, capability_id, version)
        if revision is not None:
            old = self.store.revision(capability_id, revision, platform=True)
            require(
                old["state"] == "draft", 409, "capability_immutable", "已提交或发布的版本不能编辑，请新建草稿"
            )
        return self.store.save_draft(capability_id, validate_content(kind, content), revision)

    def publish(self, kind: str, capability_id: str, revision: int, version: int) -> Row:
        self.locked(kind, capability_id, version)
        require(kind == "skill", 422, "capability_invalid", "MCP 必须经过只读工具审核")
        old = self.store.revision(capability_id, revision, platform=True)
        require(
            old["state"] in {"draft", "published"}, 409, "capability_transition_invalid", "此版本不可发布"
        )
        validate_content(kind, old["content"])
        # 重选旧已发布版本即显式回滚；企业固定版本不随目录指针自动变动。
        return self.store.transition(capability_id, revision, "published", "")

    def submit(self, capability_id: str, revision: int, version: int) -> Row:
        self.locked("mcp", capability_id, version)
        old = self.store.revision(capability_id, revision, platform=True)
        require(old["state"] == "draft", 409, "capability_transition_invalid", "仅草稿可以提交审核")
        validate_content("mcp", old["content"])
        return self.store.transition(capability_id, revision, "pending", "")

    def review(self, capability_id: str, revision: int, version: int, decision: str, reason: str) -> Row:
        self.locked("mcp", capability_id, version)
        old = self.store.revision(capability_id, revision, platform=True)
        require(old["state"] == "pending", 409, "capability_transition_invalid", "仅待审核版本可以审批")
        require(decision in {"approve", "reject"}, 422, "capability_invalid", "审批决定无效")
        validate_content("mcp", old["content"])
        return self.store.transition(
            capability_id,
            revision,
            "approved" if decision == "approve" else "rejected",
            text(reason, 2000, "审核依据"),
        )

    def disable(self, kind: str, capability_id: str, version: int, reason: str) -> Row:
        self.locked(kind, capability_id, version)
        return self.store.disable(capability_id, text(reason, 2000, "停用原因"))

    def configure(
        self, kind: str, capability_id: str, version: int, enabled: bool, revision: int | None
    ) -> Row:
        self.company()
        self.store.lock(capability_id)
        row = self.store.get(kind, capability_id)
        old = self.store.setting(capability_id)
        require(
            (old["version"] if old else 0) == version,
            409,
            "capability_setting_conflict",
            "企业配置已变化，请刷新后重试",
        )
        if enabled:
            require(revision is not None, 422, "capability_revision_required", "启用必须明确选择发布版本")
            assert revision is not None
            require(
                row["status"] in {"published", "approved"}, 409, "capability_disabled", "平台尚未发布或已停用"
            )
            target = self.store.revision(capability_id, revision)
            require(
                target["state"] == ("published" if kind == "skill" else "approved"),
                409,
                "capability_unavailable",
                "所选版本尚未发布或批准",
            )
        elif old:
            # 停用保留原版本溯源；不接受借停用请求绑定不可见的草稿。
            revision = old["selected_revision"]
        else:
            revision = None
        return self.store.save_setting(capability_id, enabled, revision)

    def audits(self, page: int, page_size: int) -> Row:
        self.platform()
        require(page >= 1 and 1 <= page_size <= 100, 422, "capability_invalid", "分页范围无效")
        return self.store.audits(page, page_size)

    def resolve_skill(self, capability_id: str, revision: int) -> Row:
        """同事务共享锁阻止撤销穿过当前快照读取。仅本人企业显式启用的固定版本可解析。

        返回正文只是 prompt 数据，不携带模型、预算或工具授权。调用者应在网络调用前
        另开短事务重新校验快照；跨提交的网络窗口无法靠数据库锁自动撤销在途请求。
        """
        self.store.lock(capability_id, shared=True)
        row = self.store.get("skill", capability_id)
        setting = self.store.setting(capability_id)
        require(
            row["status"] == "published"
            and setting is not None
            and setting["enabled"]
            and setting["selected_revision"] == revision,
            409,
            "capability_unavailable",
            "技能未启用、版本已切换或平台已停用",
        )
        target = self.store.revision(capability_id, revision)
        require(target["state"] == "published", 409, "capability_unavailable", "技能版本未发布")
        assert setting is not None
        return {
            "capability_id": capability_id,
            "revision": revision,
            "title": row["title"],
            "plain_prompt": target["content"]["plain_prompt"],
            "content_hash": target["content_hash"],
            "author_id": target["author_id"],
            "published_at": target["published_at"],
            "tenant_id": self.actor.tenant_id,
            "setting_version": setting["version"],
            "revocation_version": row["revocation_version"],
        }
