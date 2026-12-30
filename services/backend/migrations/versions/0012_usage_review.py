"""追加运营核对回执和最小只读目录权限，不改旧任务/账本或开启模型。

runtime 对回执只有 SELECT/INSERT；管理员也不能更新/删除历史。普通用户依旧
只能按 tenant+owner 看自己的 execution。降级有结案证据时拒绝丢弃记录。
"""

from alembic import op
from app.modules.usage_review.models import UsageResolution

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    table = UsageResolution.__tablename__
    UsageResolution.__table__.create(op.get_bind())
    op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
    op.execute(
        f"CREATE POLICY platform_scope ON {table} USING (current_setting('qxb.platform_admin',true)='true') WITH CHECK (current_setting('qxb.platform_admin',true)='true')"
    )
    # 继承的默认表权限可能含 UPDATE/DELETE，必须显式收窄。
    op.execute(f"REVOKE ALL ON {table} FROM qxb_runtime")
    op.execute(f"GRANT SELECT,INSERT ON {table} TO qxb_runtime")
    op.execute(
        "CREATE POLICY usage_review_catalog ON chat_execution FOR SELECT USING (current_setting('qxb.platform_admin',true)='true')"
    )


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM chat_usage_resolution)").scalar():
        raise RuntimeError("usage resolutions exist; retain audit records before downgrade")
    op.execute("DROP POLICY usage_review_catalog ON chat_execution")
    UsageResolution.__table__.drop(op.get_bind())
