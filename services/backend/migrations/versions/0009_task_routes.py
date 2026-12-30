"""增加平台分用途模型路由，保留旧默认配置，不自动发布任何新路由。

强制平台RLS和最小权限；有路由数据时拒绝无审查降级，避免隐式回退到旧接收方。
"""

from alembic import op
from app.modules.model_admin.models import ModelTaskRoute

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ModelTaskRoute.__table__.create(op.get_bind())
    op.execute("ALTER TABLE model_task_route ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE model_task_route FORCE ROW LEVEL SECURITY")
    scope = "current_setting('qxb.platform_admin',true)='true'"
    op.execute(f"CREATE POLICY platform_scope ON model_task_route USING ({scope}) WITH CHECK ({scope})")
    # 初始化数据库可能给运行角色配置表级默认权限。显式撤销再授予，避免继承 DELETE。
    op.execute("REVOKE ALL ON model_task_route FROM qxb_runtime")
    op.execute("GRANT SELECT,INSERT,UPDATE ON model_task_route TO qxb_runtime")


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM model_task_route)").scalar():
        raise RuntimeError("task routes exist; reviewed route removal required")
    ModelTaskRoute.__table__.drop(op.get_bind())
