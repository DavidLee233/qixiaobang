"""会议匿名能力只定位一份分享，不授予匿名主体查询任意私表的权限。

正文交由应用在同事务内设置目标本人RLS后持锁重验；该函数不返回正文、密钥、
文件引用或其他用户资源。降级只移除函数，不删除已有分享和用户数据。
"""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION public.qxb_meeting_share_capability(p_digest text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
    DECLARE s public.workspace_share%ROWTYPE;
    BEGIN
      IF p_digest IS DISTINCT FROM current_setting('qxb.share',true)
         OR p_digest !~ '^[a-f0-9]{64}$' THEN RETURN NULL; END IF;
      SELECT * INTO s FROM public.workspace_share WHERE token_hash=p_digest;
      IF NOT FOUND OR s.status<>'active' OR s.data->>'source_kind' IS DISTINCT FROM 'meeting'
         OR (s.data->>'expires_at')::timestamptz<=CURRENT_TIMESTAMP THEN RETURN NULL; END IF;
      RETURN jsonb_build_object('id',s.id,'tenant_id',s.tenant_id,'owner_id',s.owner_id);
    END $$;
    REVOKE ALL ON FUNCTION public.qxb_meeting_share_capability(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION public.qxb_meeting_share_capability(text) TO qxb_runtime;
    """)


def downgrade():
    op.execute("DROP FUNCTION public.qxb_meeting_share_capability(text)")
