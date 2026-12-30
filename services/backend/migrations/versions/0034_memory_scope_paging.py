"""为本人确认记忆的全量有序分页补充索引，保留旧数据和既有单列索引。"""

from alembic import op
import sqlalchemy as sa

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_workspace_memory_scope_updated_id"


def upgrade() -> None:
    """由迁移角色在版本事务内建普通 B-tree，不改变运行角色授权或行级策略。"""
    # 前三列收窄本人作用域，时间相同时仍按 ID 正序。固定列和方向，不引用
    # 未来可能变化的 ORM。普通建索引期间写入会等待，失败由迁移事务整体回滚；
    # 不跳过同名冲突，以免错误定义被标记为已升级。
    op.create_index(
        INDEX_NAME,
        "workspace_memory",
        ["tenant_id", "owner_id", "status", sa.text("updated_at DESC"), sa.text("id ASC")],
    )


def downgrade() -> None:
    """仅撤回本版本的访问路径，升级前后写入的记忆和版本均保留。"""
    op.drop_index(INDEX_NAME, table_name="workspace_memory")
