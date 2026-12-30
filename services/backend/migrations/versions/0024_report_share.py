"""报告匿名能力仅定位一份有效分享，正文必须经本人 RLS 及当前来源重新授权。

增量不变更业务表/卷/账号；只新增固定命名空间、最小 EXECUTE 权限函数。
降级仅移除函数，保留所有既有分享及经营数据；未部署此迁移时接口明确501。
"""

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.qxb_report_share_capability(p_digest text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
    DECLARE s public.workspace_share%ROWTYPE;
    BEGIN
      IF p_digest IS DISTINCT FROM current_setting('qxb.share',true)
         OR p_digest !~ '^[a-f0-9]{64}$' THEN RETURN NULL; END IF;
      SELECT * INTO s FROM public.workspace_share WHERE token_hash=p_digest;
      IF NOT FOUND OR s.status<>'active' OR s.data->>'source_kind' IS DISTINCT FROM 'report'
         OR (s.data->>'expires_at')::timestamptz<=CURRENT_TIMESTAMP THEN RETURN NULL; END IF;
      RETURN jsonb_build_object('id',s.id,'tenant_id',s.tenant_id,'owner_id',s.owner_id);
    END $$;
    REVOKE ALL ON FUNCTION public.qxb_report_share_capability(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION public.qxb_report_share_capability(text) TO qxb_runtime;
    """)


def downgrade():
    op.execute("DROP FUNCTION public.qxb_report_share_capability(text)")
