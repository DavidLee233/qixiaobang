"""外部资料领取次数与模型用量分开；运行角色只能在平台上下文访问计数。"""

from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_source_quota",
        sa.Column("day", sa.String(10), primary_key=True),
        sa.Column("started_runs", sa.Integer, nullable=False),
        sa.CheckConstraint("started_runs >= 0"),
    )
    op.execute("ALTER TABLE chat_source_quota ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE chat_source_quota FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY chat_source_quota_platform ON chat_source_quota "
        "USING (current_setting('qxb.platform_admin',true)='true') "
        "WITH CHECK (current_setting('qxb.platform_admin',true)='true')"
    )
    # 初始化角色的默认表权限包含 DELETE；显式撤销后重授，防止运行身份
    # 删除已发生的计数来重置日限额。维护和迁移仍由独立角色完成。
    op.execute("REVOKE ALL ON chat_source_quota FROM qxb_runtime")
    op.execute("GRANT SELECT, INSERT, UPDATE ON chat_source_quota TO qxb_runtime")


def downgrade() -> None:
    op.drop_table("chat_source_quota")
