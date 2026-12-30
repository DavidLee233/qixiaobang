"""跨周期事实基线增量；不改既有账号、正文、密钥或部署配置。

新私有表强制RLS；运行角色只有本人最小DML。复合外键保护租户/所有者
一致性，外键目标增加冗余唯一约束，不改既有主键。非空表禁止破坏性降级。
"""

from alembic import op
from sqlalchemy import inspect
from app.modules.task_execution.models import IntelligenceBaseline

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 早期迁移沿用ORM建表，空库重放可能已带此冗余约束；旧0024库尚无它。
    # 明确兼容两条路径，不删除/重写任何既有执行记录。
    names = {item["name"] for item in inspect(op.get_bind()).get_unique_constraints("task_execution_run")}
    if "uq_execution_baseline_owner" not in names:
        op.create_unique_constraint(
            "uq_execution_baseline_owner", "task_execution_run", ["tenant_id", "owner_id", "id"]
        )
    IntelligenceBaseline.__table__.create(op.get_bind())
    name = IntelligenceBaseline.__tablename__
    scope = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
    op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
    op.execute(f'REVOKE ALL ON "{name}" FROM PUBLIC, qxb_runtime')
    op.execute(f'CREATE POLICY owner_scope ON "{name}" FOR ALL USING ({scope}) WITH CHECK ({scope})')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{name}" TO qxb_runtime')


def downgrade() -> None:
    if (
        op.get_bind()
        .exec_driver_sql("SELECT EXISTS(SELECT 1 FROM task_execution_intelligence_baseline)")
        .scalar()
    ):
        raise RuntimeError("preserve intelligence baselines before downgrade")
    IntelligenceBaseline.__table__.drop(op.get_bind())
    op.drop_constraint("uq_execution_baseline_owner", "task_execution_run", type_="unique")
