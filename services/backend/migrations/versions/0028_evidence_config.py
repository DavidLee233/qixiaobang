"""平台外部资料配置。升级不导入部署密钥，不隐式发布，不改业务数据。"""

from alembic import op
from app.modules.evidence_admin.models import EvidenceConfig

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """复用运营作用域，强制行级安全。禁止运行角色删行绕开停用状态。"""
    EvidenceConfig.__table__.create(op.get_bind())
    op.execute("ALTER TABLE evidence_config ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE evidence_config FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON evidence_config FROM PUBLIC, qxb_runtime")
    scope = "current_setting('qxb.platform_admin',true)='true'"
    op.execute(f"CREATE POLICY scoped ON evidence_config USING ({scope}) WITH CHECK ({scope})")
    op.execute("GRANT SELECT,INSERT ON evidence_config TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(version,published_version,draft,published,draft_key,published_key,updated_at) "
        "ON evidence_config TO qxb_runtime"
    )


def downgrade() -> None:
    """已有停用、草稿或发布记录时拒绝丢失凭据或意外恢复部署策略。"""
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM evidence_config)").scalar():
        raise RuntimeError("evidence configuration exists; refusing destructive downgrade")
    EvidenceConfig.__table__.drop(op.get_bind())
