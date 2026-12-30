"""按安装实例计数的登录设备；保留已签发令牌及历史客户端兼容性。"""

from alembic import op
import sqlalchemy as sa

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for field in ("device_hash", "device_name"):
        op.add_column("identity_sessions", sa.Column(field, sa.String(64), nullable=True))
    op.add_column("identity_sessions", sa.Column("last_active", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for field in ("last_active", "device_name", "device_hash"):
        op.drop_column("identity_sessions", field)
