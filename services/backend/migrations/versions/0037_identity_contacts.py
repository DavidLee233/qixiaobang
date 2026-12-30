"""追加已验证登录标识、短期验证码、频控与平台投递配置，不改历史用户或个人资料。"""

from alembic import op
import sqlalchemy as sa

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 登录前无法依赖租户上下文，唯一索引跨租户去重；原地址和验证码不落库。
    op.create_table(
        "identity_contacts",
        sa.Column("fingerprint", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("identity_users.id"), nullable=False),
        sa.Column("channel", sa.String(8), nullable=False),
        sa.Column("masked", sa.String(128), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "channel", name="uq_contact_slot"),
    )
    op.create_table(
        "identity_challenges",
        sa.Column("slot", sa.String(64), primary_key=True),
        sa.Column("nonce", sa.String(36), nullable=False),
        sa.Column("proof", sa.String(64), nullable=False),
        sa.Column("delivered", sa.Boolean(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("expires", sa.DateTime(timezone=True), nullable=False, index=True),
    )
    op.create_table(
        "identity_limits",
        sa.Column("bucket", sa.String(64), primary_key=True),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("expires", sa.DateTime(timezone=True), nullable=False, index=True),
    )
    op.create_table(
        "identity_channels",
        sa.Column("channel", sa.String(8), primary_key=True),
        sa.Column("vendor", sa.String(12), nullable=False),
        sa.Column("signature", sa.String(100), nullable=False),
        sa.Column("template", sa.String(100), nullable=False),
        sa.Column("app_id", sa.String(32), nullable=False),
        sa.Column("credential", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("daily_limit", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.String(36), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    # 如同模型运营，只有通过平台身份校验或内部受托取件的短事务可见配置。
    op.execute("ALTER TABLE identity_channels ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE identity_channels FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY identity_delivery ON identity_channels USING (current_setting('qxb.platform_admin',true)='true') WITH CHECK (current_setting('qxb.platform_admin',true)='true')"
    )


def downgrade() -> None:
    # 有已绑定账号时降级将使新用户永久失去登录方式，拒绝静默丢失。
    if op.get_bind().execute(sa.text("SELECT 1 FROM identity_contacts LIMIT 1")).first():
        raise RuntimeError("已有验证身份，请保留登录表并回滚应用版本")
    for table in ("identity_channels", "identity_limits", "identity_challenges", "identity_contacts"):
        op.drop_table(table)
