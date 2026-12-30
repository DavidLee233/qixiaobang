"""明确确认后的文件来源账据与删源传播；不解析或导入任何既有文件。

触发器仅作用于本次状态变化文件所绑定的知识，固定search_path且无动态SQL。
原文件退出ready与所有派生版本/块清理同事务，覆盖管理员降权后的本人删源，
不需要给普通成员共享知识写权限。运行账号不能直接执行触发器函数。
"""

from alembic import op
from app.modules.document_preview.models import DocumentImport

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    DocumentImport.__table__.create(op.get_bind())
    scope = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
    op.execute("ALTER TABLE knowledge_document_import ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE knowledge_document_import FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY owner_read ON knowledge_document_import FOR SELECT USING ({scope})")
    op.execute(
        f"CREATE POLICY owner_insert ON knowledge_document_import FOR INSERT WITH CHECK (({scope}) AND (scope='private' OR current_setting('qxb.role',true)='admin'))"
    )
    op.execute("REVOKE ALL ON knowledge_document_import FROM PUBLIC, qxb_runtime")
    op.execute("GRANT SELECT, INSERT ON knowledge_document_import TO qxb_runtime")
    op.execute("""
    CREATE FUNCTION public.qxb_invalidate_document_import() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
    DECLARE source_id text;
    BEGIN
      IF OLD.state IS DISTINCT FROM 'ready' OR NEW.state='ready' THEN RETURN NEW; END IF;
      FOR source_id IN SELECT i.document_id FROM public.knowledge_document_import i
        WHERE i.tenant_id=NEW.tenant_id AND i.owner_id=NEW.owner_id AND i.file_id=NEW.id
        ORDER BY i.document_id
      LOOP
        PERFORM 1 FROM public.knowledge_document d WHERE d.id=source_id
          AND d.tenant_id=NEW.tenant_id FOR UPDATE;
        DELETE FROM public.knowledge_chunk c WHERE c.document_id=source_id AND c.tenant_id=NEW.tenant_id;
        DELETE FROM public.knowledge_revision r WHERE r.document_id=source_id AND r.tenant_id=NEW.tenant_id;
        UPDATE public.knowledge_document SET status='deleted',title='',fingerprint='',
          version=version+1,updated_at=CURRENT_TIMESTAMP
          WHERE id=source_id AND tenant_id=NEW.tenant_id AND status<>'deleted';
      END LOOP;
      RETURN NEW;
    END $$;
    REVOKE ALL ON FUNCTION public.qxb_invalidate_document_import() FROM PUBLIC,qxb_runtime;
    CREATE TRIGGER qxb_document_import_source_deleted AFTER UPDATE OF state ON public.commerce_file
    FOR EACH ROW EXECUTE FUNCTION public.qxb_invalidate_document_import();
    """)


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM knowledge_document_import)").scalar():
        raise RuntimeError("preserve confirmed document import facts before downgrade")
    op.execute("DROP TRIGGER qxb_document_import_source_deleted ON public.commerce_file")
    op.execute("DROP FUNCTION public.qxb_invalidate_document_import()")
    DocumentImport.__table__.drop(op.get_bind())
