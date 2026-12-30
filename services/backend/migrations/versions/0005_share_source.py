"""分享读能力补强：快照消息必须仍属于同一源会话，仅返回可公开字段。

保留与删除源使用的所有者锁，防止源验证和返回之间并发删除；不放宽任意私表
SELECT权限。固定函数参数名以兼容0003，降级不恢复较弱的来源约束。
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE OR REPLACE FUNCTION public.qxb_public_share(p_digest text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public AS $$
    DECLARE s public.workspace_share%ROWTYPE;
    BEGIN
      IF p_digest IS DISTINCT FROM current_setting('qxb.share',true) OR length(p_digest)<>64 THEN
        RETURN NULL;
      END IF;
      SELECT * INTO s FROM public.workspace_share WHERE token_hash=p_digest;
      IF NOT FOUND OR s.status<>'active' OR (s.data->>'expires_at')::timestamptz<=CURRENT_TIMESTAMP THEN
        RETURN NULL;
      END IF;
      PERFORM 1 FROM public.workspace_scope WHERE tenant_id=s.tenant_id AND owner_id=s.owner_id FOR UPDATE;
      IF NOT EXISTS (SELECT 1 FROM public.workspace_conversation c
        WHERE c.id=s.data->>'conversation_id' AND c.tenant_id=s.tenant_id AND c.owner_id=s.owner_id AND c.status='active') THEN
        RETURN NULL;
      END IF;
      IF jsonb_array_length(s.data::jsonb->'messages') NOT BETWEEN 1 AND 100 OR EXISTS
        (SELECT 1 FROM jsonb_array_elements(s.data::jsonb->'messages') m
        WHERE NOT EXISTS(SELECT 1 FROM public.workspace_message src WHERE src.id=m->>'id'
         AND src.tenant_id=s.tenant_id AND src.owner_id=s.owner_id AND src.status='active'
         AND src.conversation_id=s.data->>'conversation_id')) THEN
        RETURN NULL;
      END IF;
      RETURN jsonb_build_object('messages',
        (SELECT jsonb_agg(jsonb_build_object('role',m.value->>'role','content',m.value->>'content') ORDER BY m.ordinality)
         FROM jsonb_array_elements(s.data::jsonb->'messages') WITH ORDINALITY AS m(value,ordinality)),
        'expires_at',s.data->>'expires_at');
    END $$;
    REVOKE ALL ON FUNCTION public.qxb_public_share(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION public.qxb_public_share(text) TO qxb_runtime;
    """)


def downgrade():
    # 安全约束向后兼容0004，故不主动恢复较弱校验；显式保留注释便于回滚审阅。
    pass
