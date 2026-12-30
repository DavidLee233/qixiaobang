"""会议/报告阶段计量、独立单位技术池及只追加运营回执；不触碰现有账号/文件。

默认开关关闭；DDL不发放额度、不改密钥或模型路由。双权属强制RLS与最小列更新
权限保留冻结计划不可变，平台只额外读计量事实；非空降级拒绝丢弃收费证据。
"""

from alembic import op
from app.modules.task_usage.models import TaskCharge, TaskQuota, TaskResolution

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

TABLES = (TaskCharge.__table__, TaskQuota.__table__, TaskResolution.__table__)
OWNER = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
PLATFORM = "current_setting('qxb.platform_admin',true)='true'"


def upgrade() -> None:
    for table in TABLES:
        table.create(op.get_bind())
        name = table.name
        op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON "{name}" FROM PUBLIC, qxb_runtime')
    op.execute(f"CREATE POLICY scoped_read ON task_usage_charge FOR SELECT USING (({OWNER}) OR ({PLATFORM}))")
    op.execute(f"CREATE POLICY scoped_insert ON task_usage_charge FOR INSERT WITH CHECK ({OWNER})")
    op.execute(
        f"CREATE POLICY scoped_update ON task_usage_charge FOR UPDATE USING ({OWNER}) WITH CHECK ({OWNER})"
    )
    op.execute("GRANT SELECT,INSERT ON task_usage_charge TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(lease_token,state,version,input_tokens,output_tokens,audio_ms,settled_points) ON task_usage_charge TO qxb_runtime"
    )
    op.execute(f"CREATE POLICY internal_quota ON task_usage_quota USING ({PLATFORM}) WITH CHECK ({PLATFORM})")
    op.execute("GRANT SELECT,INSERT,UPDATE ON task_usage_quota TO qxb_runtime")
    op.execute(f"CREATE POLICY internal_read ON task_usage_resolution FOR SELECT USING ({PLATFORM})")
    op.execute(f"CREATE POLICY internal_insert ON task_usage_resolution FOR INSERT WITH CHECK ({PLATFORM})")
    op.execute("GRANT SELECT,INSERT ON task_usage_resolution TO qxb_runtime")


def downgrade() -> None:
    for table in TABLES:
        if op.get_bind().exec_driver_sql(f'SELECT EXISTS(SELECT 1 FROM "{table.name}")').scalar():
            raise RuntimeError("task usage evidence exists; refusing destructive downgrade")
    for table in reversed(TABLES):
        table.drop(op.get_bind())
