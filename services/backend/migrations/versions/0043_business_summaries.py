"""0043 多行动综合评价。仅新增空表，不从已有行动和复盘推断历史评价。"""

from alembic import op
import sqlalchemy as sa

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """逻辑引用批准轮次；原卡归发起人，独立撰写的评价由派发人本人注销时清理。"""
    op.create_table(
        "business_summary",
        sa.Column("matter_id", sa.String(36), primary_key=True),
        sa.Column("matter_version", sa.Integer, primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("snapshot", sa.String(64), nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.UniqueConstraint("tenant_id", "owner_id", "request_key", name="uq_summary_request"),
        sa.CheckConstraint("matter_version > 0 AND version > 0"),
    )
    op.execute("ALTER TABLE business_summary ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE business_summary FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON business_summary FROM qxb_runtime")
    op.execute("GRANT SELECT, INSERT, DELETE ON business_summary TO qxb_runtime")
    # 不授予 UPDATE。读旧评价用于标识过时，不要求新增的行动已经复盘；
    # 但每次读写都要有本企业在职身份和当前这一轮批准权限。
    own = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
    visible = f"""{own} AND current_setting('qxb.role',true)='admin'
        AND EXISTS (SELECT 1 FROM identity_users u WHERE u.tenant_id=business_summary.tenant_id
            AND u.id=business_summary.owner_id AND u.active AND u.role='admin')
        AND EXISTS (SELECT 1 FROM business_matter m WHERE m.tenant_id=business_summary.tenant_id
            AND m.id=business_summary.matter_id AND m.version=business_summary.matter_version
            AND m.approver_id=business_summary.owner_id AND m.status='approved')"""
    op.execute(f"CREATE POLICY summary_visible ON business_summary FOR SELECT USING ({visible})")
    # 写入时数据库再次验证数量和逐项终态。缺失复盘也算不合格，不能由 SQL 的 NULL
    # 三值逻辑漏过。指纹、乐观版本及数值口径由同一事项锁下的用例核对。
    active = """a.tenant_id=business_summary.tenant_id AND a.matter_id=business_summary.matter_id
        AND a.matter_version=business_summary.matter_version AND a.dispatcher_id=business_summary.owner_id
        AND a.status<>'cancelled'"""
    op.execute(f"""CREATE POLICY summary_append ON business_summary FOR INSERT WITH CHECK (
        {visible} AND (SELECT count(*) FROM business_action a WHERE {active})>=2
        AND NOT EXISTS (SELECT 1 FROM business_action a WHERE {active}
            AND (a.status<>'completed' OR COALESCE((
                SELECT r.status FROM business_review r WHERE r.tenant_id=a.tenant_id
                AND r.owner_id=a.dispatcher_id AND r.action_id=a.id AND r.action_version=a.version
                ORDER BY r.version DESC LIMIT 1), '') NOT IN ('confirmed','dismissed'))))""")
    # 注销先撤销访问。即使已降权、原卡已修订或删除，仍需允许本人事务执行
    # DELETE ... RETURNING；该命令同时需要受限的 SELECT 策略。
    cleanup = f"""{own} AND EXISTS (SELECT 1 FROM workspace_deletion_request d
        WHERE d.tenant_id=business_summary.tenant_id AND d.owner_id=business_summary.owner_id
        AND d.data->>'access_revoked'='true')"""
    op.execute(f"CREATE POLICY summary_cleanup_read ON business_summary FOR SELECT USING ({cleanup})")
    op.execute(f"CREATE POLICY summary_cleanup ON business_summary FOR DELETE USING ({cleanup})")


def downgrade() -> None:
    """禁止因强制行策略隐藏数据而误删非空表，检查期间阻止并发写入。"""
    op.execute("SET LOCAL row_security = off")
    op.execute("LOCK TABLE business_summary IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM business_summary)")):
        raise RuntimeError("已有综合评价，请保留数据表并回退应用")
    op.drop_table("business_summary")
