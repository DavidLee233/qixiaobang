"""新增通知私有事实，保持既有账号/文件/密钥/配置；不为旧提醒回补投递。

运行角色只能访问本人设备/投递/尝试/回执；五表均强制RLS。复合外键
阻止跨租户/所有者接线。非空表拒绝降级，不能误删已发生的投递事实。
"""

from alembic import op
from app.modules.notification_delivery.models import Device, Delivery, Attempt, Receipt, ReceiptEvent

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

TABLES = (Device.__table__, Delivery.__table__, Attempt.__table__, Receipt.__table__, ReceiptEvent.__table__)


def upgrade() -> None:
    for table in TABLES:
        table.create(op.get_bind())
        name = table.name
        scope = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
        op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
        op.execute(f'REVOKE ALL ON "{name}" FROM PUBLIC, qxb_runtime')
        op.execute(f'CREATE POLICY owner_scope ON "{name}" FOR ALL USING ({scope}) WITH CHECK ({scope})')
        op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{name}" TO qxb_runtime')


def downgrade() -> None:
    if any(
        op.get_bind().exec_driver_sql(f'SELECT EXISTS(SELECT 1 FROM "{table.name}")').scalar()
        for table in TABLES
    ):
        raise RuntimeError("preserve notification facts before downgrade")
    for table in reversed(TABLES):
        table.drop(op.get_bind())
