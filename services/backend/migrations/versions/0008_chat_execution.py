"""扩展可靠对话的配置快照、用量记录与平台日token上限；不自动开启外发。

运行身份只获必要读写；execution按双权属强制RLS，quota只允许受信平台
上下文。迁移不读取密钥、修改路由或既有数据；有账务记录时拒绝直接降级。
"""

from alembic import op
from app.modules.chat.models import ChatExecution, ChatQuota

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    for model in (ChatExecution, ChatQuota):
        model.__table__.create(connection)
        table = model.__tablename__
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        scope = (
            "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
            if model is ChatExecution
            else "current_setting('qxb.platform_admin',true)='true'"
        )
        op.execute(f'CREATE POLICY access_scope ON "{table}" USING ({scope}) WITH CHECK ({scope})')
        op.execute(f'GRANT SELECT,INSERT,UPDATE ON "{table}" TO qxb_runtime')


def downgrade() -> None:
    connection = op.get_bind()
    for table in ("chat_execution", "chat_quota"):
        if connection.exec_driver_sql(f'SELECT EXISTS(SELECT 1 FROM "{table}")').scalar():
            raise RuntimeError("usage evidence exists; reviewed reconciliation required before downgrade")
    for model in (ChatExecution, ChatQuota):
        model.__table__.drop(connection)
