"""平台语义配置、一次尝试事实及双权属派生向量；无默认配置/外发/额度。"""

from alembic import op
from app.modules.semantic_admin.models import SemanticConfig
import sqlalchemy as sa
from app.modules.semantic_memory.models import SemanticRun

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None
# 固定原始 0022 的向量表结构。直接引用最新 ORM 会在空库重放时提前建出
# 0035 的副本列，导致后续迁移重复加列，也无法复现旧库升级。
_VECTOR = sa.Table(
    "semantic_memory_vector",
    sa.MetaData(),
    sa.Column("tenant_id", sa.String(36), primary_key=True),
    sa.Column("owner_id", sa.String(36), primary_key=True),
    sa.Column("source_id", sa.String(36), primary_key=True),
    sa.Column("source_version", sa.Integer(), nullable=False),
    sa.Column("fingerprint", sa.String(64), nullable=False),
    sa.Column("space", sa.String(64), nullable=False),
    sa.Column("vector", sa.JSON(), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)
TABLES = (SemanticConfig.__table__, SemanticRun.__table__, _VECTOR)


def upgrade() -> None:
    for table in TABLES:
        table.create(op.get_bind())
        name = table.name
        op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON "{name}" FROM PUBLIC,qxb_runtime')
        scope = (
            "current_setting('qxb.platform_admin',true)='true'"
            if table is SemanticConfig.__table__
            else "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true) AND owner_id<>''"
        )
        op.execute(f'CREATE POLICY scoped ON "{name}" USING ({scope}) WITH CHECK ({scope})')
        op.execute(f'GRANT SELECT,INSERT ON "{name}" TO qxb_runtime')
    op.execute(
        "GRANT UPDATE(version,data,encrypted_key,enabled,updated_at) ON semantic_config TO qxb_runtime"
    )
    op.execute("GRANT UPDATE(status,result_ids,error_code) ON semantic_memory_run TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(source_version,fingerprint,space,vector,updated_at),DELETE ON semantic_memory_vector TO qxb_runtime"
    )


def downgrade() -> None:
    for table in TABLES:
        if op.get_bind().exec_driver_sql(f'SELECT EXISTS(SELECT 1 FROM "{table.name}")').scalar():
            raise RuntimeError("semantic configuration or evidence exists; refusing destructive downgrade")
    for table in reversed(TABLES):
        table.drop(op.get_bind())
