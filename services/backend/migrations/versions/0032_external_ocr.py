"""独立 OCR：旧任务不回填授权，旧平台账据保持原价与防重键。"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """兼容已有 0031，也兼容早期迁移直接用当前 ORM 建表的空库。

    旧版的三个 CHECK 由 PostgreSQL 自动命名，按涉及的列精确选取，
    不删除金额、结果状态或其他无关约束。所有变更与版本号同事务生效。
    """
    op.execute("ALTER TABLE document_ocr_job ADD COLUMN IF NOT EXISTS external_host varchar(253)")
    op.execute("ALTER TABLE document_ocr_job ADD COLUMN IF NOT EXISTS route_stamp varchar(64)")
    op.execute("GRANT UPDATE(external_host,route_stamp) ON document_ocr_job TO qxb_runtime")
    op.execute("ALTER TABLE evidence_call ADD COLUMN IF NOT EXISTS scope_digest varchar(64)")
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_evidence_scope_day ON evidence_call(kind,utc_day,scope_digest)
    """)
    op.execute("""
    DO $migration$
    DECLARE legacy record;
    BEGIN
      FOR legacy IN
        SELECT c.conname FROM pg_constraint c
        WHERE c.conrelid='public.evidence_call'::regclass AND c.contype='c'
          AND c.conname <> 'ck_evidence_route_step'
          AND (SELECT array_agg(a.attname::text ORDER BY a.attname)
               FROM pg_attribute a WHERE a.attrelid=c.conrelid AND a.attnum=ANY(c.conkey))
              IN (ARRAY['kind'],ARRAY['origin'],ARRAY['published_version','step'])
      LOOP
        EXECUTE format('ALTER TABLE public.evidence_call DROP CONSTRAINT %I',legacy.conname);
      END LOOP;
      IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.evidence_call'::regclass
                     AND conname='ck_evidence_route_step') THEN
        ALTER TABLE public.evidence_call ADD CONSTRAINT ck_evidence_route_step CHECK (
          (kind='ocr' AND origin='ocr' AND step BETWEEN 1 AND 96 AND published_version>0
           AND scope_digest IS NOT NULL AND length(scope_digest)=64) OR
          (kind IN ('search','web','document') AND origin IN ('decision','intelligence')
           AND step BETWEEN 0 AND 12 AND published_version>=0 AND scope_digest IS NULL));
      END IF;
    END $migration$;
    """)


def downgrade() -> None:
    """强制 RLS 下无法靠空查询证明无其他企业任务，拒绝破坏性降级。"""
    raise RuntimeError("preserve OCR authorization and metered calls; restore a verified snapshot")
