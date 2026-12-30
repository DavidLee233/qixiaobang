"""知识库权属隔离：企业成员可读共享材料，只有企业管理员可修改共享正文。

共享锁允许企业成员在授权检索中加锁，不赋予共享文档写权。运行角色无DDL；
删除派生块/版本需要受限DELETE，文档主行仅写墓碑，不授权物理DELETE。
"""

from alembic import op
from app.modules.knowledge.models import KnowledgeChunk, KnowledgeDocument, KnowledgeRevision, KnowledgeScope

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

MODELS = (KnowledgeScope, KnowledgeDocument, KnowledgeRevision, KnowledgeChunk)


def upgrade() -> None:
    tenant = "tenant_id=current_setting('qxb.tenant',true)"
    personal = "owner_id=current_setting('qxb.user',true)"
    visible = f"({tenant}) AND ({personal} OR owner_id='')"
    writable = f"({tenant}) AND ({personal} OR (owner_id='' AND current_setting('qxb.role',true)='admin'))"
    for model in MODELS:
        model.__table__.create(op.get_bind())
        table = model.__tablename__
        write = visible if model is KnowledgeScope else writable
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        op.execute(f'CREATE POLICY visible ON "{table}" FOR SELECT USING ({visible})')
        op.execute(f'CREATE POLICY insert_owned ON "{table}" FOR INSERT WITH CHECK ({write})')
        op.execute(f'CREATE POLICY update_owned ON "{table}" FOR UPDATE USING ({write}) WITH CHECK ({write})')
        grants = "SELECT,INSERT,UPDATE"
        if model in (KnowledgeRevision, KnowledgeChunk):
            grants += ",DELETE"
            op.execute(f'CREATE POLICY delete_owned ON "{table}" FOR DELETE USING ({write})')
        op.execute(f'REVOKE ALL ON "{table}" FROM qxb_runtime')
        op.execute(f'GRANT {grants} ON "{table}" TO qxb_runtime')


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM knowledge_document)").scalar():
        raise RuntimeError("knowledge records exist; reviewed export and cleanup required")
    for model in reversed(MODELS):
        model.__table__.drop(op.get_bind())
