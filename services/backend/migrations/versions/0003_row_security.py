"""为真实运行账号冻结租户/私有RLS；匿名分享只经有界SECURITY DEFINER函数。"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None
TABLES = [
    "commerce_account",
    "commerce_batch",
    "commerce_budget",
    "commerce_file",
    "commerce_ledger",
    "commerce_operation",
    "commerce_order",
    "commerce_subscription",
    "commerce_allocation",
    "commerce_chunk",
    "workspace_company_draft",
    "workspace_company_profile",
    "workspace_consent",
    "workspace_conversation",
    "workspace_deletion_request",
    "workspace_diagnostic",
    "workspace_feedback",
    "workspace_memory",
    "workspace_message",
    "workspace_notification",
    "workspace_profile",
    "workspace_revision",
    "workspace_scope",
    "workspace_share",
    "workspace_task",
    "workspace_watch_settings",
    "workspace_watch_topic",
]
TENANT = "current_setting('qxb.tenant', true)"
USER = "current_setting('qxb.user', true)"


def upgrade():
    for table in TABLES:
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        scope = f"tenant_id = {TENANT} AND (owner_id = {USER} OR owner_id = '')"
        op.execute(f'CREATE POLICY scope ON "{table}" USING ({scope}) WITH CHECK ({scope})')
    op.execute("ALTER TABLE commerce_referral ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE commerce_referral FORCE ROW LEVEL SECURITY")
    op.execute(f"""CREATE POLICY scope ON commerce_referral USING
       ((tenant_id={TENANT} AND invitee_id={USER}) OR
        (inviter_tenant_id={TENANT} AND inviter_id={USER}))
       WITH CHECK ((tenant_id={TENANT} AND invitee_id={USER}) OR
        (inviter_tenant_id={TENANT} AND inviter_id={USER}))""")
    op.execute("ALTER TABLE commerce_referral_code ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE commerce_referral_code FORCE ROW LEVEL SECURITY")
    op.execute(f"""CREATE POLICY code_read ON commerce_referral_code FOR SELECT USING
      ((tenant_id={TENANT} AND owner_id={USER}) OR code=current_setting('qxb.referral_code',true))""")
    op.execute(f"""CREATE POLICY code_write ON commerce_referral_code FOR INSERT
       WITH CHECK (tenant_id={TENANT} AND owner_id={USER})""")
    # 函数仅返回选定快照，绑定分享令牌散列；表所有者是隔离迁移角色。
    # 使用固定 search_path 和完全限定表名，禁止动态 SQL / 参数派生的表名。
    op.execute("""
    CREATE FUNCTION public.qxb_public_share(p_digest text) RETURNS jsonb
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
      IF EXISTS (SELECT 1 FROM jsonb_array_elements(s.data::jsonb->'messages') m
        WHERE NOT EXISTS(SELECT 1 FROM public.workspace_message src WHERE src.id=m->>'id'
         AND src.tenant_id=s.tenant_id AND src.owner_id=s.owner_id AND src.status='active')) THEN
        RETURN NULL;
      END IF;
      RETURN jsonb_build_object('messages',s.data::jsonb->'messages','expires_at',s.data->>'expires_at');
    END $$;
    REVOKE ALL ON FUNCTION public.qxb_public_share(text) FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION public.qxb_public_share(text) TO qxb_runtime;
    """)


def downgrade():
    op.execute("DROP FUNCTION IF EXISTS public.qxb_public_share(text)")
    for table in TABLES + ["commerce_referral", "commerce_referral_code"]:
        for policy in ["scope", "code_read", "code_write"]:
            op.execute(f'DROP POLICY IF EXISTS {policy} ON "{table}"')
        op.execute(f'ALTER TABLE "{table}" DISABLE ROW LEVEL SECURITY')
