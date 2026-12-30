"""EXT-06：仅新增平台调用凭据表，不改写旧配置、业务数据或秘密。"""

from alembic import op
from app.modules.evidence_admin.models import EvidenceCall

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """业务角色仅在平台作用域内读写，结果更新不能改写许可或费用快照。"""
    EvidenceCall.__table__.create(op.get_bind())
    op.execute("ALTER TABLE evidence_call ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE evidence_call FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON evidence_call FROM PUBLIC, qxb_runtime")
    scope = "current_setting('qxb.platform_admin',true)='true'"
    op.execute(f"CREATE POLICY scoped ON evidence_call USING ({scope}) WITH CHECK ({scope})")
    op.execute("GRANT SELECT,INSERT ON evidence_call TO qxb_runtime")
    op.execute("GRANT UPDATE(outcome,finished_at) ON evidence_call TO qxb_runtime")


def downgrade() -> None:
    """不允许靠降级丢失当日额度、待核对记录或跨日防重键。"""
    op.execute("SET LOCAL qxb.platform_admin = 'true'")
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM evidence_call)").scalar():
        raise RuntimeError("external call history exists; refusing destructive downgrade")
    EvidenceCall.__table__.drop(op.get_bind())
