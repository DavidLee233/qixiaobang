"""新增可靠对话意图和事件，不删除或改写已有用户/消息/模型配置。

迁移必须使用专用DDL身份；运行账号仅获必要读写，事件只追加。RLS按企业和
所有者双重隔离；消息正文不复制入任务或事件。降级遇到数据拒绝执行，防止
误删任务证据；上线需独立项目备份及迁移验证，本文件存在不代表NAS已升级。
"""

from alembic import op
from app.modules.chat.models import ChatEvent, ChatRun

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    for model in (ChatRun, ChatEvent):
        model.__table__.create(connection)
        table = model.__tablename__
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        scope = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
        op.execute(f'CREATE POLICY owner_scope ON "{table}" USING ({scope}) WITH CHECK ({scope})')
        privileges = "SELECT,INSERT,UPDATE" if model is ChatRun else "SELECT,INSERT"
        op.execute(f'GRANT {privileges} ON "{table}" TO qxb_runtime')


def downgrade() -> None:
    connection = op.get_bind()
    for table in ("chat_run", "chat_event"):
        if connection.exec_driver_sql(f'SELECT EXISTS(SELECT 1 FROM "{table}")').scalar():
            raise RuntimeError("chat data exists; downgrade requires reviewed retention procedure")
    for model in (ChatEvent, ChatRun):
        model.__table__.drop(connection)
