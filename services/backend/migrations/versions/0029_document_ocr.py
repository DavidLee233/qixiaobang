"""临时长扫描件任务。空表升级不解析历史文件，不改变原知识、文件及密钥。"""

from alembic import op
from app.modules.document_preview.models import OcrJob

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """只允许本人读写，禁止删除行或改权属。清理函数只处理触发事件自己的行。

    源文件退出 ready、同意代次变化和申请注销与任务正文清除共用事务。即便
    用户撤回后再同意，旧任务也不能复活。失败回滚时原草稿也随事务恢复。
    """
    OcrJob.__table__.create(op.get_bind())
    scope = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)"
    op.execute("ALTER TABLE document_ocr_job ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE document_ocr_job FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY scoped ON document_ocr_job USING ({scope}) WITH CHECK ({scope})")
    op.execute("REVOKE ALL ON document_ocr_job FROM PUBLIC,qxb_runtime")
    op.execute("GRANT SELECT, INSERT ON document_ocr_job TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(job_id,parser_version,source_digest,permission,status,reason,attempt,completed_pages,"
        "total_pages,blocks,checkpoint,lease,lease_until,updated_at,expires_at) ON document_ocr_job TO qxb_runtime"
    )
    op.execute("""
    CREATE FUNCTION public.qxb_forget_ocr_draft() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
    DECLARE target_file text;
    BEGIN
      IF TG_TABLE_NAME='commerce_file' THEN
        IF OLD.state IS DISTINCT FROM 'ready' OR NEW.state='ready' THEN RETURN NEW; END IF;
        target_file := NEW.id;
      END IF;
      UPDATE public.document_ocr_job SET
        status='cancelled', reason=CASE WHEN target_file IS NULL THEN 'ocr_access_revoked'
          ELSE 'ocr_source_changed' END,
        blocks='[]'::json, checkpoint='', permission='', source_digest='', completed_pages=0,
        lease=NULL, lease_until=NULL, updated_at=CURRENT_TIMESTAMP
      WHERE tenant_id=NEW.tenant_id AND owner_id=NEW.owner_id
        AND (target_file IS NULL OR file_id=target_file) AND status NOT IN ('cancelled','expired');
      RETURN NEW;
    END $$;
    REVOKE ALL ON FUNCTION public.qxb_forget_ocr_draft() FROM PUBLIC,qxb_runtime;
    CREATE TRIGGER qxb_ocr_source AFTER UPDATE OF state ON public.commerce_file
        FOR EACH ROW EXECUTE FUNCTION public.qxb_forget_ocr_draft();
    CREATE TRIGGER qxb_ocr_consent AFTER INSERT OR UPDATE OF status,version ON public.workspace_consent
        FOR EACH ROW EXECUTE FUNCTION public.qxb_forget_ocr_draft();
    CREATE TRIGGER qxb_ocr_deletion AFTER INSERT ON public.workspace_deletion_request
        FOR EACH ROW EXECUTE FUNCTION public.qxb_forget_ocr_draft();
    """)


def downgrade() -> None:
    """保留任务和追溯事实，禁止自动降级丢失未确认草稿。"""
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM document_ocr_job)").scalar():
        raise RuntimeError("preserve document OCR jobs before downgrade")
    op.execute("DROP TRIGGER qxb_ocr_source ON public.commerce_file")
    op.execute("DROP TRIGGER qxb_ocr_consent ON public.workspace_consent")
    op.execute("DROP TRIGGER qxb_ocr_deletion ON public.workspace_deletion_request")
    op.execute("DROP FUNCTION public.qxb_forget_ocr_draft()")
    OcrJob.__table__.drop(op.get_bind())
