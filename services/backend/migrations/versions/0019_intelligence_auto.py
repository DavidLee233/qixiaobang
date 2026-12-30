"""追加本人自动情报周期、采集意图与网页证据，所有旧数据和配置保持。

只创建空表，不生成周期或读取密钥；双权属RLS及复合外键保护来源。运行角色
没有删除/改写意图固定字段权限，账号清理仅抹正文。非空降级拒绝丢失执行事实。
"""

from alembic import op
from app.modules.intelligence_auto.models import AutoEvidence, AutoScan, AutoSchedule

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for model in (AutoSchedule, AutoScan, AutoEvidence):
        table = model.__table__
        table.create(op.get_bind())
        name = table.name
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {name} FROM PUBLIC, qxb_runtime")
        op.execute(
            f"CREATE POLICY scoped ON {name} USING (tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)) WITH CHECK (tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true))"
        )
        op.execute(f"GRANT SELECT,INSERT ON {name} TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(version,enabled,interval_hours,queries,authorization_stamp,next_run_at,attention) ON intelligence_auto_schedule TO qxb_runtime"
    )
    op.execute(
        "GRANT UPDATE(version,status,lease_token,lease_until,dispatched,requests,source_count,task_id,reason,queries) ON intelligence_auto_scan TO qxb_runtime"
    )
    op.execute("GRANT UPDATE(title,content,url) ON intelligence_auto_evidence TO qxb_runtime")


def downgrade() -> None:
    for model in (AutoEvidence, AutoScan, AutoSchedule):
        if op.get_bind().exec_driver_sql(f"SELECT EXISTS(SELECT 1 FROM {model.__tablename__})").scalar():
            raise RuntimeError("automatic intelligence records exist; refusing destructive downgrade")
    for model in (AutoEvidence, AutoScan, AutoSchedule):
        model.__table__.drop(op.get_bind())
