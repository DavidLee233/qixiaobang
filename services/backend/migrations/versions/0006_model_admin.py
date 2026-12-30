"""平台模型控制面，仅新增表/权限，不改变企业表或启用外部模型。

运行身份必须由接口验证平台名单后在事务内设置上下文；Worker仅在
受信调度器内设置此标记。RLS是应用身份上下文防线，不声称抵抗已被攻陷
的运行进程。主密钥单独部署，迁移/数据库不生成或保存主密钥。
"""

from alembic import op
from app.modules.model_admin.models import ModelProfile, ModelControl, ModelDiagnostic, ModelAudit

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    for model in (ModelProfile, ModelControl, ModelDiagnostic, ModelAudit):
        model.__table__.create(connection)
        table = model.__tablename__
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f"CREATE POLICY platform_scope ON {table} USING (current_setting('qxb.platform_admin',true)='true') WITH CHECK (current_setting('qxb.platform_admin',true)='true')"
        )
        op.execute(f"GRANT SELECT,INSERT,UPDATE,DELETE ON {table} TO qxb_runtime")
    op.execute("INSERT INTO model_control(id,version) VALUES ('main',1)")
    op.execute("REVOKE UPDATE,DELETE ON model_audit FROM qxb_runtime")


def downgrade():
    # 只支持空控制面撤销；含配置/审计时必须先按留存与Key轮换手册处理。
    connection = op.get_bind()
    for table in ("model_audit", "model_diagnostic", "model_profile"):
        if connection.exec_driver_sql(f"SELECT EXISTS(SELECT 1 FROM {table})").scalar():
            raise RuntimeError("model admin data exists; downgrade requires reviewed retention procedure")
    for model in (ModelDiagnostic, ModelAudit, ModelControl, ModelProfile):
        model.__table__.drop(connection)
