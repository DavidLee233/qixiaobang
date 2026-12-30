"""0041 经营复盘：保留既有决定、行动和记忆，不从历史验收自动推断经验。"""

from alembic import op
import sqlalchemy as sa

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """行动与版本组成唯一键；一笔操作必须连同本人创建的记忆在同一事务生效。"""
    op.create_table(
        "business_review",
        sa.Column("action_id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("action_version", sa.Integer, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("memory_id", sa.String(36)),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "action_id"], ["business_action.tenant_id", "business_action.id"]
        ),
        sa.UniqueConstraint("tenant_id", "owner_id", "request_key", name="uq_review_request"),
        sa.UniqueConstraint("memory_id", name="uq_review_memory"),
        sa.CheckConstraint(
            "version > 0 AND action_version > 0 AND status IN ('pending','confirmed','dismissed')"
        ),
        sa.CheckConstraint(
            "(status='confirmed')=(memory_id IS NOT NULL) AND (version>1 OR status='pending')"
        ),
    )
    op.execute("ALTER TABLE business_review ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE business_review FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON business_review FROM qxb_runtime")
    op.execute("GRANT SELECT, INSERT, DELETE ON business_review TO qxb_runtime")
    # 复盘包含实绩和管理者判断。参与行动不代表可查看复盘；即使曾经批准过，
    # 也要满足当前轮授权、已验收版本和本企业管理员身份。不同于独立的手写记忆，
    # 原授权撤回后无法再读取旧复盘。更新一律插入新版本，运行角色无 UPDATE。
    own = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
    visible = f"""{own} AND current_setting('qxb.role',true)='admin' AND EXISTS (
        SELECT 1 FROM business_action a JOIN business_matter m
        ON m.tenant_id=a.tenant_id AND m.id=a.matter_id AND m.version=a.matter_version
        WHERE a.tenant_id=business_review.tenant_id AND a.id=business_review.action_id
        AND a.version=business_review.action_version AND a.status='completed'
        AND a.dispatcher_id=business_review.owner_id AND m.status='approved'
        AND m.approver_id=business_review.owner_id)"""
    op.execute(f"CREATE POLICY review_visible ON business_review FOR SELECT USING ({visible})")
    op.execute(f"""CREATE POLICY review_append ON business_review FOR INSERT WITH CHECK (
        {visible} AND (memory_id IS NULL OR EXISTS (
          SELECT 1 FROM workspace_memory w WHERE w.id=business_review.memory_id
          AND w.tenant_id=business_review.tenant_id AND w.owner_id=business_review.owner_id
          AND w.status='active' AND w.data->>'review_id'=business_review.action_id)))""")
    # 注销时角色或原事项授权可能已失效。带 WHERE / RETURNING 的删除也需要 SELECT
    # 策略，故只有已撤销访问的本人注销事务可以清理不可见草稿，不能删除他人记录。
    cleanup = f"""{own} AND EXISTS (SELECT 1 FROM workspace_deletion_request d
        WHERE d.tenant_id=business_review.tenant_id AND d.owner_id=business_review.owner_id
        AND d.data->>'access_revoked'='true')"""
    op.execute(f"CREATE POLICY review_cleanup_read ON business_review FOR SELECT USING ({cleanup})")
    op.execute(f"CREATE POLICY review_cleanup ON business_review FOR DELETE USING ({cleanup})")


def downgrade() -> None:
    """强制 RLS 下不能用普通查询判空；存在履约记录时保留表，仅允许回退应用。"""
    op.execute("SET LOCAL row_security = off")
    op.execute("LOCK TABLE business_review IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM business_review)")):
        raise RuntimeError("已有经营复盘，请保留数据表并回退应用")
    op.drop_table("business_review")
