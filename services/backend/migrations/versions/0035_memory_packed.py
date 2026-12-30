"""本人高维记忆的可选无损副本。原始 JSON、版本、索引及行级策略均不改动。"""

from alembic import op
import sqlalchemy as sa

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """不设默认值、不批量改写旧行；在同一迁移事务内只增补副本列的更新权。"""
    op.add_column("semantic_memory_vector", sa.Column("packed", sa.LargeBinary(), nullable=True))
    op.execute("GRANT UPDATE(packed) ON semantic_memory_vector TO qxb_runtime")


def downgrade() -> None:
    """先停止新版读写，再仅移除派生副本；旧客户端继续使用原 JSON。"""
    op.drop_column("semantic_memory_vector", "packed")
