"""运行权限加固：共享企业写限制、只追加账本及推荐领取不可改绑。

只修改本项目角色/策略，不重置数据。商品维护必须使用离线迁移/维护连接；
HTTP运行连接只能读商品。降级仅恢复上一版本权限，不自动删除业务数据。
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    tenant = "current_setting('qxb.tenant',true)"
    user = "current_setting('qxb.user',true)"
    admin = "current_setting('qxb.role',true)='admin'"
    for table in [
        "workspace_company_draft",
        "workspace_company_profile",
        "workspace_scope",
        "workspace_revision",
    ]:
        readable = f"tenant_id={tenant} AND (owner_id={user} OR owner_id='')"
        writable = f"tenant_id={tenant} AND (owner_id={user} OR (owner_id='' AND {admin}))"
        op.execute(f'DROP POLICY scope ON "{table}"')
        op.execute(f'CREATE POLICY scope ON "{table}" USING ({readable}) WITH CHECK ({writable})')
    op.execute("REVOKE UPDATE,DELETE ON commerce_ledger,commerce_operation FROM qxb_runtime")
    op.execute("REVOKE INSERT,UPDATE,DELETE ON commerce_product FROM qxb_runtime")
    op.execute("REVOKE UPDATE,DELETE ON commerce_referral FROM qxb_runtime")
    op.execute("GRANT UPDATE(reward_claimed) ON commerce_referral TO qxb_runtime")
    op.execute("DROP POLICY scope ON commerce_referral")
    op.execute(f"""CREATE POLICY read_scope ON commerce_referral FOR SELECT USING
      ((tenant_id={tenant} AND invitee_id={user}) OR (inviter_tenant_id={tenant} AND inviter_id={user}))""")
    op.execute(f"""CREATE POLICY bind_scope ON commerce_referral FOR INSERT WITH CHECK
      (tenant_id={tenant} AND invitee_id={user} AND invitee_id<>inviter_id AND
       EXISTS (SELECT 1 FROM commerce_referral_code c WHERE c.code=current_setting('qxb.referral_code',true)
       AND c.tenant_id=inviter_tenant_id AND c.owner_id=inviter_id))""")
    op.execute(f"""CREATE POLICY claim_scope ON commerce_referral FOR UPDATE USING
      (inviter_tenant_id={tenant} AND inviter_id={user} AND NOT reward_claimed)
      WITH CHECK (inviter_tenant_id={tenant} AND inviter_id={user} AND reward_claimed)""")


def downgrade():
    op.execute("GRANT UPDATE,DELETE ON commerce_ledger,commerce_operation,commerce_referral TO qxb_runtime")
    op.execute("GRANT INSERT,UPDATE,DELETE ON commerce_product TO qxb_runtime")
    for name in ["read_scope", "bind_scope", "claim_scope"]:
        op.execute(f"DROP POLICY {name} ON commerce_referral")
    tenant = "current_setting('qxb.tenant',true)"
    user = "current_setting('qxb.user',true)"
    op.execute(f"""CREATE POLICY scope ON commerce_referral USING
      ((tenant_id={tenant} AND invitee_id={user}) OR (inviter_tenant_id={tenant} AND inviter_id={user}))
      WITH CHECK ((tenant_id={tenant} AND invitee_id={user}) OR (inviter_tenant_id={tenant} AND inviter_id={user}))""")
    for table in [
        "workspace_company_draft",
        "workspace_company_profile",
        "workspace_scope",
        "workspace_revision",
    ]:
        scope = f"tenant_id={tenant} AND (owner_id={user} OR owner_id='')"
        op.execute(f'DROP POLICY scope ON "{table}"')
        op.execute(f'CREATE POLICY scope ON "{table}" USING ({scope}) WITH CHECK ({scope})')
