"""沙盒逐笔冲减和渠道核对。仅增加空表，历史整退和原支付事件不改写。"""

from alembic import op

from app.modules.commerce.models import PaymentRefund, RefundDelivery

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 先创建退款事实再建渠道外键。复用原支付表的强制所有者策略，运行角色
    # 只能追加，不得修订已核验金额或补删渠道证据；无会话作用域时拒绝。
    for model in (PaymentRefund, RefundDelivery):
        model.__table__.create(op.get_bind())
        table = model.__tablename__
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC, qxb_runtime")
        op.execute(
            f"CREATE POLICY owner_scope ON {table} USING "
            "(tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true))"
        )
        op.execute(f"GRANT SELECT, INSERT ON {table} TO qxb_runtime")


def downgrade() -> None:
    # 旧程序会把逐笔事件解释为整退。必须先停写并证明无增量事实，不能丢表降级。
    op.execute("LOCK TABLE commerce_payment_refund, commerce_refund_delivery IN ACCESS EXCLUSIVE MODE")
    op.execute("SET LOCAL row_security = off")
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM commerce_payment_refund)").scalar():
        raise RuntimeError("存在逐笔退款，禁止降级丢失金额和对账依据")
    op.drop_table("commerce_refund_delivery")
    op.drop_table("commerce_payment_refund")
