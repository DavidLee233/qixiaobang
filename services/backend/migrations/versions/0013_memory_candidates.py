"""受控本地候选：本人强制 RLS 与来源版本唯一；不改变既有数据或外发开关。"""

from alembic import op
from app.modules.memory_candidates.models import MemoryCandidate

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    MemoryCandidate.__table__.create(op.get_bind())
    op.execute("ALTER TABLE memory_candidate ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE memory_candidate FORCE ROW LEVEL SECURITY")
    scope = "tenant_id = current_setting('qxb.tenant',true) AND owner_id = current_setting('qxb.user',true) AND owner_id <> ''"
    op.execute(
        f"CREATE POLICY memory_candidate_scope ON memory_candidate USING ({scope}) WITH CHECK ({scope})"
    )
    # 禁止运行身份删除拒绝/幂等证据；清理只抹正文和标记失效，不重开旧任务。
    op.execute("REVOKE ALL ON memory_candidate FROM qxb_runtime")
    op.execute("GRANT SELECT, INSERT, UPDATE ON memory_candidate TO qxb_runtime")


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM memory_candidate)").scalar():
        raise RuntimeError("memory candidates exist; reviewed retention procedure required")
    MemoryCandidate.__table__.drop(op.get_bind())
