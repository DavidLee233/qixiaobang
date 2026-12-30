"""经营事项及决策版本；仅新增表，不转换任何历史问答或会议。"""

from alembic import op
import sqlalchemy as sa

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def scope() -> list[sa.Column[str]]:
    return [sa.Column(k, sa.String(36), nullable=False) for k in ("tenant_id", "owner_id")]


def parent() -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "owner_id", "matter_id"],
        ["business_matter.tenant_id", "business_matter.owner_id", "business_matter.id"],
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "business_matter",
        sa.Column("id", sa.String(36), primary_key=True),
        *scope(),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("card_version", sa.Integer, nullable=False),
        sa.Column("shared_from", sa.Integer),
        sa.Column("approver_id", sa.String(36)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "owner_id", "id", name="uq_matter_scope"),
        sa.CheckConstraint("""version >= card_version AND card_version > 0 AND
          ((status='draft' AND shared_from IS NULL AND approver_id IS NULL) OR
          (status IN ('pending','approved','rejected','deferred','needs_info')
           AND approver_id IS NOT NULL AND shared_from IS NOT NULL AND shared_from BETWEEN card_version AND version))"""),
    )
    op.create_index("ix_matter_owner", "business_matter", ["tenant_id", "owner_id", "updated_at"])
    op.create_index("ix_matter_inbox", "business_matter", ["tenant_id", "approver_id", "updated_at"])
    op.create_table(
        "business_revision",
        sa.Column("matter_id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        *scope(),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("approver_id", sa.String(36)),
        sa.Column("card_version", sa.Integer, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("card", sa.JSON, nullable=False),
        sa.Column("reason", sa.String(2000)),
        sa.Column("selected_option_id", sa.String(36)),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        parent(),
        sa.UniqueConstraint("tenant_id", "actor_id", "request_key", name="uq_matter_request"),
        sa.CheckConstraint("(status='approved') = (selected_option_id IS NOT NULL)"),
    )
    op.create_table(
        "business_source",
        sa.Column("matter_id", sa.String(36), primary_key=True),
        sa.Column("card_version", sa.Integer, primary_key=True),
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("source_id", sa.String(36), primary_key=True),
        sa.Column("source_version", sa.Integer, nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        *scope(),
        parent(),
    )
    op.create_index("ix_matter_source", "business_source", ["tenant_id", "owner_id", "kind", "source_id"])

    for table, permissions in (
        ("business_matter", "SELECT, INSERT, UPDATE, DELETE"),
        ("business_revision", "SELECT, INSERT"),
        ("business_source", "SELECT, INSERT"),
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM qxb_runtime")
        op.execute(f"GRANT {permissions} ON {table} TO qxb_runtime")

    # 业务角色来自每请求的认证上下文。审批人仅能从待处理状态写入决定；
    # 版本必须由当次操作者追加，子表不授予直接更新、删除或跨用户读取来源的权限。
    tenant = "tenant_id=current_setting('qxb.tenant',true)"
    uid = "current_setting('qxb.user',true)"
    own = f"owner_id={uid}"
    assigned = f"approver_id={uid} AND current_setting('qxb.role',true)='admin'"
    op.execute(f"CREATE POLICY mine ON business_matter USING ({tenant} AND {own})")
    op.execute(f"CREATE POLICY inbox ON business_matter FOR SELECT USING ({tenant} AND {assigned})")
    op.execute(f"""CREATE POLICY decide ON business_matter FOR UPDATE USING
        ({tenant} AND {assigned} AND status='pending') WITH CHECK
        ({tenant} AND {assigned} AND status IN ('approved','rejected','deferred','needs_info'))""")
    op.execute(f"CREATE POLICY personal_links ON business_source USING ({tenant} AND {own})")
    op.execute(f"""CREATE POLICY read_version ON business_revision FOR SELECT USING
        ({tenant} AND ({own} OR ({assigned} AND EXISTS (
          SELECT 1 FROM business_matter m WHERE m.id=business_revision.matter_id
          AND m.approver_id={uid} AND business_revision.version>=m.shared_from))))""")
    op.execute(f"""CREATE POLICY append_version ON business_revision FOR INSERT WITH CHECK
        ({tenant} AND actor_id={uid} AND ({own} OR ({assigned} AND EXISTS (
          SELECT 1 FROM business_matter m WHERE m.id=business_revision.matter_id
          AND m.approver_id={uid} AND m.version=business_revision.version AND m.status=business_revision.status))))""")


def downgrade() -> None:
    # 强制行安全下不能用普通 SELECT 判空；禁止在不可见数据时误删。
    op.execute("SET LOCAL row_security = off")
    op.execute("LOCK TABLE business_matter IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM business_matter)")):
        raise RuntimeError("已有经营事项，请仅回滚应用并保留数据库")
    for table in ("business_source", "business_revision", "business_matter"):
        op.drop_table(table)
