"""0045 只增空表：企业经营指标版本和个人草稿关联。不会从私有材料反推指标。"""

from alembic import op
import sqlalchemy as sa

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "business_metric",
        sa.Column("tenant_id", sa.String(36), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        *[
            sa.Column(name, sa.String(size), nullable=name == "actual")
            for name, size in (
                ("series", 64),
                ("name", 60),
                ("unit", 16),
                ("direction", 12),
                ("period_start", 10),
                ("period_end", 10),
                ("target", 18),
                ("actual", 18),
                ("threshold", 18),
                ("source", 200),
                ("risk", 12),
                ("intent", 64),
                ("digest", 64),
            )
        ],
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "intent", name="uq_metric_intent"),
        sa.CheckConstraint("version > 0 AND period_start <= period_end"),
        sa.CheckConstraint("risk IN ('healthy','warning','critical','pending')"),
        sa.CheckConstraint("direction IN ('at_least','at_most')"),
    )
    # 只在第一版判重，修订不会覆盖旧记录；同名不同期复用口径。
    op.create_index(
        "uq_metric_period",
        "business_metric",
        ["tenant_id", "series", "period_start", "period_end"],
        unique=True,
        postgresql_where=sa.text("version = 1"),
    )
    op.create_table(
        "metric_origin",
        sa.Column("tenant_id", sa.String(36), primary_key=True),
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("owner_id", sa.String(36), primary_key=True),
        sa.Column("matter_id", sa.String(36), nullable=False),
        sa.Column("intent", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "id", "version"],
            ["business_metric.tenant_id", "business_metric.id", "business_metric.version"],
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "owner_id", "matter_id"],
            ["business_matter.tenant_id", "business_matter.owner_id", "business_matter.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "intent", name="uq_metric_origin_intent"),
        sa.UniqueConstraint("matter_id", name="uq_metric_origin_matter"),
    )
    for table in ("business_metric", "metric_origin"):
        # 只允许追加；即使应用错误地绕过管理员校验，降权和跨企访问也会被阻止。
        scope = f"""tenant_id=current_setting('qxb.tenant',true)
            AND current_setting('qxb.role',true)='admin'
            AND EXISTS (SELECT 1 FROM identity_users u WHERE u.tenant_id={table}.tenant_id
                AND u.id=current_setting('qxb.user',true) AND u.active AND u.role='admin')"""
        if table == "metric_origin":
            scope += " AND owner_id=current_setting('qxb.user',true)"
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM qxb_runtime")
        op.execute(f"GRANT SELECT, INSERT ON {table} TO qxb_runtime")
        op.execute(f"CREATE POLICY metric_visible ON {table} FOR SELECT USING ({scope})")
        op.execute(f"CREATE POLICY metric_append ON {table} FOR INSERT WITH CHECK ({scope})")


def downgrade() -> None:
    """禁止误删企业历史；无旁路权限时由数据库拒绝，而非把不可见误作空表。"""
    op.execute("SET LOCAL row_security = off")
    op.execute("LOCK TABLE business_metric, metric_origin IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM business_metric)")):
        raise RuntimeError("已有指标数据，请保留表并回退应用")
    op.drop_table("metric_origin")
    op.drop_table("business_metric")
