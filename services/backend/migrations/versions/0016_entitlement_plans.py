"""只增沙盒周期计划；历史账户、订单、批次及容量不变。

运行角色只能在本人 RLS 范围追加方案和推进游标，不可修改额度/期限/归属，
不可删除或截断。非空降级拒绝，避免丢失发放进度而重复发放。
"""

from alembic import op
from app.modules.commerce.models import EntitlementPlan

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    EntitlementPlan.__table__.create(op.get_bind())
    op.execute("ALTER TABLE commerce_entitlement_plan ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE commerce_entitlement_plan FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON commerce_entitlement_plan FROM PUBLIC, qxb_runtime")
    op.execute(
        "CREATE POLICY owner_scope ON commerce_entitlement_plan USING "
        "(tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true))"
    )
    op.execute("GRANT SELECT, INSERT ON commerce_entitlement_plan TO qxb_runtime")
    op.execute("GRANT UPDATE(next_cycle,status) ON commerce_entitlement_plan TO qxb_runtime")


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM commerce_entitlement_plan)").scalar():
        raise RuntimeError("entitlement progress exists; preserve cycle evidence before downgrade")
    EntitlementPlan.__table__.drop(op.get_bind())
