"""为新沙盒订单增加不可改绑的交易凭证、事件记录和商品周期。旧订单不回填。"""

from alembic import op
import sqlalchemy as sa
from app.modules.commerce.models import PaymentEvent, PaymentReceipt

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 已有商品以后新下单按月；旧快照不含周期，禁止推断旧权益或改变旧账单。
    op.add_column("commerce_product", sa.Column("months", sa.Integer(), nullable=False, server_default="1"))
    op.create_check_constraint("ck_product_months", "commerce_product", "months IN (1,12)")
    op.create_unique_constraint("uq_order_owner", "commerce_order", ["id", "tenant_id", "owner_id"])
    op.execute("REVOKE UPDATE, DELETE ON commerce_order FROM qxb_runtime")
    op.execute("GRANT UPDATE(state) ON commerce_order TO qxb_runtime")
    for model in (PaymentReceipt, PaymentEvent):
        model.__table__.create(op.get_bind())
        table = model.__tablename__
        # 即便受限运行角色漏拼作用域也不能跨所有者读写或改写已核验凭证。
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC, qxb_runtime")
        op.execute(
            f"CREATE POLICY owner_scope ON {table} USING "
            "(tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true))"
        )
        op.execute(f"GRANT SELECT, INSERT ON {table} TO qxb_runtime")


def downgrade() -> None:
    # 降级会丢失交易去重依据或抹去购买时长；有新业务数据时只能走备份恢复。
    op.execute(
        "LOCK TABLE commerce_order, commerce_product, commerce_payment_receipt IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("SET LOCAL row_security = off")
    if (
        op.get_bind()
        .exec_driver_sql(
            "SELECT EXISTS(SELECT 1 FROM commerce_payment_receipt) OR "
            "EXISTS(SELECT 1 FROM commerce_product WHERE months<>1) OR "
            "EXISTS(SELECT 1 FROM commerce_order WHERE snapshot->>'months' IS NOT NULL)"
        )
        .scalar()
    ):
        raise RuntimeError("已有新版沙盒订单或商品，禁止直接降级")
    op.drop_table("commerce_payment_event")
    op.drop_table("commerce_payment_receipt")
    op.execute("GRANT UPDATE, DELETE ON commerce_order TO qxb_runtime")
    op.drop_constraint("uq_order_owner", "commerce_order", type_="unique")
    op.drop_constraint("ck_product_months", "commerce_product", type_="check")
    op.drop_column("commerce_product", "months")
