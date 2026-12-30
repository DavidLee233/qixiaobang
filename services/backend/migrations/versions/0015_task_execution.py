"""报告、会议及情报执行的增量存储；不修改任何既有业务记录。

意图和事件按企业及本人隔离，后台必须逐主体设置事务上下文。运行角色只获
必要读写，事件键仅追加；清理正文使用 UPDATE 留最小幂等记录。禁止非空降级，
避免丢失尚待核对的在途执行事实。外部调用和 NAS 配置不属于迁移职责。
"""

from alembic import op
from app.modules.task_execution.models import ExecutionRun, IntelligenceEvent

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

TABLES = (ExecutionRun.__table__, IntelligenceEvent.__table__)
SCOPE = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"


def upgrade() -> None:
    for table in TABLES:
        table.create(op.get_bind())
        name = table.name
        op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON "{name}" FROM PUBLIC, qxb_runtime')
        op.execute(f'CREATE POLICY owner_read ON "{name}" FOR SELECT USING ({SCOPE})')
        op.execute(f'CREATE POLICY owner_insert ON "{name}" FOR INSERT WITH CHECK ({SCOPE})')
        op.execute(f'GRANT SELECT, INSERT ON "{name}" TO qxb_runtime')
    op.execute(
        f"CREATE POLICY owner_update ON task_execution_run FOR UPDATE USING ({SCOPE}) WITH CHECK ({SCOPE})"
    )
    op.execute(
        "GRANT UPDATE(title,provider_key,status,version,attempt,stage,fingerprint,error_code,retry_allowed,lease_token,lease_until,dispatched,usage_state,result,checkpoint,updated_at) ON task_execution_run TO qxb_runtime"
    )


def downgrade() -> None:
    for table in TABLES:
        if op.get_bind().exec_driver_sql(f'SELECT EXISTS(SELECT 1 FROM "{table.name}")').scalar():
            raise RuntimeError("task execution records exist; preserve execution evidence before downgrade")
    for table in reversed(TABLES):
        table.drop(op.get_bind())
