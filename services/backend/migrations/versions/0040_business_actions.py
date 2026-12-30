"""经营行动及履约事件。新增空表，旧批准记录不自动派工。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.schema import SchemaItem

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def execution() -> list[SchemaItem]:
    """当前投影与事件历史使用相同边界，100% 只对应验收完成。"""
    return [
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("progress", sa.Integer, nullable=False),
        sa.Column("due_date", sa.Date, nullable=False),
        sa.CheckConstraint(
            "status IN ('todo','in_progress','blocked','pending_review','completed','cancelled')"
        ),
        sa.CheckConstraint(
            "version > 0 AND progress BETWEEN 0 AND 100 AND (status='completed')=(progress=100)"
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "business_action",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer, nullable=False),
        *execution(),
        sa.Column("matter_id", sa.String(36), nullable=False),
        sa.Column("matter_version", sa.Integer, nullable=False),
        sa.Column("dispatcher_id", sa.String(36), nullable=False),
        sa.Column("assignee_id", sa.String(36), nullable=False),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("criteria", sa.String(2000), nullable=False),
        sa.Column("intent", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("matter_version > 0"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_action_scope"),
        sa.UniqueConstraint("tenant_id", "intent", name="uq_action_intent"),
    )
    op.create_index("ix_action_dispatcher", "business_action", ["tenant_id", "dispatcher_id", "updated_at"])
    op.create_index("ix_action_assignee", "business_action", ["tenant_id", "assignee_id", "updated_at"])
    op.create_index("ix_action_matter", "business_action", ["tenant_id", "matter_id", "matter_version"])
    op.create_table(
        "business_action_event",
        sa.Column("action_id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        *execution(),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("operation", sa.String(20), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("note", sa.String(2000), nullable=False),
        sa.Column("evidence", sa.String(2000)),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "action_id"],
            ["business_action.tenant_id", "business_action.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "actor_id", "request_key", name="uq_action_request"),
        sa.CheckConstraint("(operation='submit')=(evidence IS NOT NULL)"),
        sa.CheckConstraint("(operation='create')=(version=1)"),
    )
    for table in ("business_action", "business_action_event"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM qxb_runtime")
        op.execute(f"GRANT SELECT, INSERT ON {table} TO qxb_runtime")
    # 运行角色只能推进履约字段，不能改派人员、篡改决定版本或修改已经提交的凭证。
    op.execute(
        "GRANT UPDATE (version, status, progress, updated_at, due_date) ON business_action TO qxb_runtime"
    )
    tenant = "tenant_id=current_setting('qxb.tenant',true)"
    user = "current_setting('qxb.user',true)"
    dispatch = f"dispatcher_id={user} AND current_setting('qxb.role',true)='admin'"
    participant = f"{tenant} AND (assignee_id={user} OR ({dispatch}))"
    op.execute(f"CREATE POLICY action_read ON business_action FOR SELECT USING ({participant})")
    op.execute(
        f"CREATE POLICY action_change ON business_action FOR UPDATE USING ({participant}) WITH CHECK ({participant})"
    )
    # 仅当前获批版本可以派工。授权到期后，既有行动继续独立按参与人可见。
    op.execute(f"""CREATE POLICY action_create ON business_action FOR INSERT WITH CHECK (
        {tenant} AND {dispatch} AND status='todo' AND version=1 AND progress=0 AND EXISTS (
        SELECT 1 FROM business_matter m WHERE m.id=business_action.matter_id
        AND m.tenant_id=business_action.tenant_id AND m.status='approved'
        AND m.version=business_action.matter_version AND m.approver_id={user}))""")
    # 历史通过主表强制行策略鉴权，不能仅凭事件编号读取；追加时核实操作人及投影。
    parent = "a.id=business_action_event.action_id AND a.tenant_id=business_action_event.tenant_id"
    op.execute(f"""CREATE POLICY event_read ON business_action_event FOR SELECT USING (
        {tenant} AND EXISTS (SELECT 1 FROM business_action a WHERE {parent}))""")
    op.execute(f"""CREATE POLICY event_append ON business_action_event FOR INSERT WITH CHECK (
        {tenant} AND actor_id={user} AND EXISTS (SELECT 1 FROM business_action a WHERE {parent}
        AND a.version=business_action_event.version AND a.status=business_action_event.status
        AND a.progress=business_action_event.progress AND a.due_date=business_action_event.due_date
        AND ((a.assignee_id={user} AND operation IN ('start','progress','block','resume','submit'))
        OR (a.dispatcher_id={user} AND current_setting('qxb.role',true)='admin'
        AND operation IN ('create','accept','return','extend','cancel')))))""")


def downgrade() -> None:
    # RLS 下不可把“不在当前视野”当成空表。无法确认空库时拒绝降级。
    op.execute("SET LOCAL row_security = off")
    op.execute("LOCK TABLE business_action IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM business_action)")):
        raise RuntimeError("已有经营行动，请回滚应用并保留数据表")
    op.drop_table("business_action_event")
    op.drop_table("business_action")
