"""技能/MCP 控制面独立增量：四张新表、强制 RLS、最小运行权限。

父版本为 0013；升级不修改旧业务表、真实调用开关、角色或部署配置。专属
qxb.capability_admin 上下文不会授予模型管理等其它模块权限。版本正文提交后
由数据库触发器保护不可变；审计无 UPDATE/DELETE/TRUNCATE 权限。降级只在
四表全空时允许，保留作者、企业选择与审计证据，不能静默丢弃业务记录。
"""

from alembic import op
from app.modules.capability_admin.models import (
    Capability,
    CapabilityAudit,
    CapabilityRevision,
    CapabilitySetting,
)

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

TABLES = (
    Capability.__table__,
    CapabilityRevision.__table__,
    CapabilitySetting.__table__,
    CapabilityAudit.__table__,
)
PLATFORM = "current_setting('qxb.capability_admin',true) = 'true'"
AUTHENTICATED = "COALESCE(current_setting('qxb.tenant',true),'') <> '' AND COALESCE(current_setting('qxb.user',true),'') <> ''"
TENANT = "tenant_id = current_setting('qxb.tenant',true) AND " + AUTHENTICATED
ADMIN = TENANT + " AND current_setting('qxb.role',true) = 'admin'"


def upgrade() -> None:
    for table in TABLES:
        table.create(op.get_bind())
        op.execute(f'ALTER TABLE "{table.name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table.name}" FORCE ROW LEVEL SECURITY')
        # 覆盖部署默认权限，PUBLIC 与运行身份均先归零，再按用途授予。
        op.execute(f'REVOKE ALL ON "{table.name}" FROM PUBLIC, qxb_runtime')

    for name, visible in (
        ("capability_catalog", "active_revision IS NOT NULL"),
        ("capability_revision", "state IN ('published','approved')"),
    ):
        op.execute(
            f"CREATE POLICY catalog_read ON {name} FOR SELECT USING (({PLATFORM}) OR (({AUTHENTICATED}) AND {visible}))"
        )
        op.execute(f"CREATE POLICY platform_insert ON {name} FOR INSERT WITH CHECK ({PLATFORM})")
        op.execute(
            f"CREATE POLICY platform_update ON {name} FOR UPDATE USING ({PLATFORM}) WITH CHECK ({PLATFORM})"
        )
        op.execute(f"GRANT SELECT, INSERT ON {name} TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(status,version,latest_revision,active_revision,revocation_version,updated_by,updated_at) ON capability_catalog TO qxb_runtime"
    )
    op.execute(
        "GRANT UPDATE(state,content,content_hash,author_id,published_at,reviewed_by,review_reason) ON capability_revision TO qxb_runtime"
    )

    # 所选版本由复合 FK 保证属于同一能力；RLS 再拒绝企业直接启用未审工具/草稿。
    approved = """NOT enabled OR EXISTS (
        SELECT 1 FROM capability_catalog c JOIN capability_revision r ON r.capability_id=c.id
        WHERE c.id=capability_company_setting.capability_id
          AND r.revision=capability_company_setting.selected_revision
          AND ((c.kind='skill' AND c.status='published' AND r.state='published')
            OR (c.kind='mcp' AND c.status='approved' AND r.state='approved'))
    )"""
    op.execute(f"CREATE POLICY company_read ON capability_company_setting FOR SELECT USING ({TENANT})")
    op.execute(
        f"CREATE POLICY company_insert ON capability_company_setting FOR INSERT WITH CHECK (({ADMIN}) AND ({approved}))"
    )
    op.execute(
        f"CREATE POLICY company_update ON capability_company_setting FOR UPDATE USING ({ADMIN}) WITH CHECK (({ADMIN}) AND ({approved}))"
    )
    op.execute("GRANT SELECT, INSERT ON capability_company_setting TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(selected_revision,enabled,version,updated_by,updated_at) ON capability_company_setting TO qxb_runtime"
    )

    op.execute(f"CREATE POLICY audit_read ON capability_audit FOR SELECT USING (({PLATFORM}) OR ({ADMIN}))")
    op.execute(f"""CREATE POLICY audit_append ON capability_audit FOR INSERT WITH CHECK (
        actor_id=current_setting('qxb.user',true) AND (
            (({PLATFORM}) AND tenant_id='') OR ({ADMIN})
        ))""")
    op.execute("GRANT SELECT, INSERT ON capability_audit TO qxb_runtime")

    # 只保护新表，不安装到其它模块；函数不提升权限且固定 search_path。
    op.execute("""CREATE FUNCTION capability_revision_immutable() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF OLD.capability_id IS DISTINCT FROM NEW.capability_id
               OR OLD.revision IS DISTINCT FROM NEW.revision
               OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
                RAISE EXCEPTION 'capability revision identity is immutable';
            END IF;
            IF OLD.state <> 'draft' AND (
                OLD.content::text IS DISTINCT FROM NEW.content::text
                OR OLD.content_hash IS DISTINCT FROM NEW.content_hash
                OR OLD.author_id IS DISTINCT FROM NEW.author_id
            ) THEN
                RAISE EXCEPTION 'submitted capability content is immutable';
            END IF;
            IF NOT (
                (OLD.state='draft' AND NEW.state IN ('draft','pending','published'))
                OR (OLD.state='pending' AND NEW.state IN ('approved','rejected'))
                OR (OLD.state IN ('published','approved','rejected') AND NEW.state=OLD.state)
            ) THEN
                RAISE EXCEPTION 'invalid capability revision transition';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("REVOKE ALL ON FUNCTION capability_revision_immutable() FROM PUBLIC, qxb_runtime")
    op.execute("""CREATE TRIGGER capability_revision_guard BEFORE UPDATE ON capability_revision
        FOR EACH ROW EXECUTE FUNCTION capability_revision_immutable()""")


def downgrade() -> None:
    for table in TABLES:
        if op.get_bind().exec_driver_sql(f'SELECT EXISTS(SELECT 1 FROM "{table.name}")').scalar():
            raise RuntimeError("capability records exist; preserve audited revisions before downgrade")
    for table in reversed(TABLES):
        table.drop(op.get_bind())
    op.execute("DROP FUNCTION capability_revision_immutable()")
