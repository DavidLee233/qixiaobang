"""0046：每条语句按在职身份收紧委托审批、版本和行动权限，保留本人事项清理通道。"""

from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 请求事务开始时写入的角色不会随另一连接的降权自动改变。非关联 EXISTS 只核对
    # 当前企业、身份和角色，不依赖业务行；行所属企业和参与关系仍由原策略逐行限定。
    # READ COMMITTED 可在下一语句的快照中看到撤权；不承诺打断已开始执行的语句。
    member_query = """
        SELECT 1 FROM public.identity_users u
        WHERE u.id=current_setting('qxb.user',true)
          AND u.tenant_id=current_setting('qxb.tenant',true)
          AND u.active"""
    active = f"EXISTS ({member_query})"
    current_member = f"EXISTS ({member_query} AND u.role=current_setting('qxb.role',true))"
    # 0039 的本人分支也用于注销后的受控清理。维护入口只设置企业和本人，
    # 删除前的查询和 DELETE RETURNING 需要可见原行；不能借此新增或改写事项。
    cleanup = """owner_id=current_setting('qxb.user',true) AND EXISTS (
        SELECT 1 FROM public.workspace_deletion_request d
        WHERE d.tenant_id=current_setting('qxb.tenant',true)
          AND d.owner_id=current_setting('qxb.user',true)
          AND d.data->>'access_revoked'='true'
    )"""
    # 行动没有本人清理分支，负责人和派发人均须在职。事件、附件及业务复盘
    # 的正常访问继续经父行动过滤，离职负责人的任务仍可由在职派发人转派。
    delegation = f"""(owner_id=current_setting('qxb.user',true) AND {active})
        OR (current_setting('qxb.role',true)='admin' AND {current_member})"""
    for table, visible, writable in (
        ("business_matter", f"({delegation}) OR ({cleanup})", delegation),
        ("business_revision", delegation, delegation),
        ("business_source", active, active),
        ("business_action", current_member, current_member),
    ):
        # 使用限制策略与既有许可取交集，既过滤原行，也拒绝用旧身份追加和更改。
        # 表名和条件都是本迁移常量；策略随迁移事务一并生效，不改写任何历史行。
        op.execute(f"""CREATE POLICY live_delegation ON public.{table}
            AS RESTRICTIVE FOR ALL TO qxb_runtime
            USING ({visible}) WITH CHECK ({writable})""")


def downgrade() -> None:
    # 只移除本次限制；降级会恢复旧事务信任旧角色的行为，须先排空旧请求。
    for table in ("business_action", "business_source", "business_revision", "business_matter"):
        op.execute(f"DROP POLICY live_delegation ON public.{table}")
