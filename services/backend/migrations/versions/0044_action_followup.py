"""行动交接及受限附件授权。保留旧版事件与请求摘要，不复制私人文件。"""

from alembic import op
import sqlalchemy as sa

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("business_action_event", sa.Column("previous_assignee_id", sa.String(36)))
    op.add_column("business_action_event", sa.Column("new_assignee_id", sa.String(36)))
    op.create_check_constraint(
        "ck_transfer_pair",
        "business_action_event",
        """
        (operation='reassign' AND previous_assignee_id IS NOT NULL AND new_assignee_id IS NOT NULL
         AND previous_assignee_id<>new_assignee_id)
        OR (operation<>'reassign' AND previous_assignee_id IS NULL AND new_assignee_id IS NULL)""",
    )
    # 原行策略仅限定参与人，增加列级更新权时必须额外限制谁能变更负责人、哪些状态可交接。
    # 旧负责人可能已离职，因此只验证派发人和新负责人。禁止借转派修改进度或绕过再次验收。
    op.execute("""CREATE FUNCTION public.qxb_transfer_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        BEGIN
          IF NEW.assignee_id IS NOT DISTINCT FROM OLD.assignee_id THEN RETURN NEW; END IF;
          IF OLD.tenant_id IS DISTINCT FROM current_setting('qxb.tenant',true)
             OR OLD.dispatcher_id IS DISTINCT FROM current_setting('qxb.user',true)
             OR current_setting('qxb.role',true) IS DISTINCT FROM 'admin'
             OR OLD.status IN ('completed','cancelled')
             OR NEW.status <> (CASE WHEN OLD.status='pending_review' THEN 'in_progress' ELSE OLD.status END)
             OR NEW.progress<>OLD.progress OR NEW.due_date<>OLD.due_date OR NEW.version<>OLD.version+1
             OR NOT EXISTS (SELECT 1 FROM public.identity_users u WHERE u.tenant_id=OLD.tenant_id
                AND u.active AND u.id=OLD.dispatcher_id AND u.role='admin')
             OR NOT EXISTS (SELECT 1 FROM public.identity_users u WHERE u.tenant_id=OLD.tenant_id
                AND u.active AND u.id=NEW.assignee_id) THEN
            RAISE EXCEPTION 'invalid transfer' USING ERRCODE='42501';
          END IF;
          RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER transfer_guard BEFORE UPDATE OF assignee_id ON business_action
                  FOR EACH ROW EXECUTE FUNCTION public.qxb_transfer_guard()""")
    op.execute("GRANT UPDATE (assignee_id) ON business_action TO qxb_runtime")
    op.execute("""CREATE POLICY transfer_append ON business_action_event FOR INSERT WITH CHECK (
        tenant_id=current_setting('qxb.tenant',true) AND actor_id=current_setting('qxb.user',true)
        AND current_setting('qxb.role',true)='admin' AND operation='reassign'
        AND EXISTS (SELECT 1 FROM business_action a WHERE a.id=business_action_event.action_id
          AND a.tenant_id=business_action_event.tenant_id AND a.dispatcher_id=business_action_event.actor_id
          AND a.assignee_id=business_action_event.new_assignee_id AND a.version=business_action_event.version
          AND a.status=business_action_event.status AND a.progress=business_action_event.progress
          AND a.due_date=business_action_event.due_date))""")
    op.create_table(
        "business_action_proof",
        sa.Column("action_id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("file_id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.CheckConstraint("size_bytes BETWEEN 1 AND 10485760 AND sha256 ~ '^[a-f0-9]{64}$'"),
        sa.ForeignKeyConstraint(
            ["action_id", "version"],
            ["business_action_event.action_id", "business_action_event.version"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "action_id"],
            ["business_action.tenant_id", "business_action.id"],
            ondelete="CASCADE",
        ),
    )
    op.execute("ALTER TABLE business_action_proof ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE business_action_proof FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON business_action_proof FROM qxb_runtime")
    op.execute("GRANT SELECT,INSERT ON business_action_proof TO qxb_runtime")
    op.execute("""CREATE POLICY proof_submit ON business_action_proof FOR INSERT WITH CHECK (
        tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)
        AND EXISTS (SELECT 1 FROM business_action_event e JOIN business_action a ON a.id=e.action_id
            WHERE e.action_id=business_action_proof.action_id AND e.version=business_action_proof.version
            AND e.tenant_id=business_action_proof.tenant_id AND e.operation='submit'
            AND e.actor_id=business_action_proof.owner_id AND a.version=e.version AND a.assignee_id=e.actor_id)
        AND EXISTS (SELECT 1 FROM commerce_file f WHERE f.id=business_action_proof.file_id
            AND f.tenant_id=business_action_proof.tenant_id AND f.owner_id=business_action_proof.owner_id
            AND f.state='ready' AND f.purpose='document' AND f.name=business_action_proof.name
            AND f.size_bytes=business_action_proof.size_bytes AND f.received_bytes=f.size_bytes))""")
    # 两条授权路径使用同一权限谓词。固定命名空间，最小返回列，不允许按文件号任意查询。
    access = """p.tenant_id=current_setting('qxb.tenant',true)
        AND u.id=current_setting('qxb.user',true) AND u.active AND u.role=current_setting('qxb.role',true)
        AND ((a.assignee_id=u.id AND p.owner_id=u.id) OR (a.dispatcher_id=u.id AND u.role='admin'))"""
    op.execute(f"""CREATE POLICY proof_read ON business_action_proof FOR SELECT USING (
        EXISTS (SELECT 1 FROM business_action a JOIN identity_users u ON a.tenant_id=u.tenant_id
        WHERE a.id=business_action_proof.action_id AND a.tenant_id=business_action_proof.tenant_id
        AND {access.replace("p.", "business_action_proof.")}))""")
    # 不修改私人文件和分片的任何 RLS 策略；仅允许读取曾由本人显式绑定的这一份清单。
    op.execute(f"""CREATE FUNCTION public.qxb_action_proof(aid text,v integer)
      RETURNS TABLE(part integer,owner_key text,file_key text,filename text,nbytes bigint,object_key text)
      LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
      SELECT c.index,p.owner_id::text,p.file_id::text,f.name::text,f.size_bytes,c.storage_key::text
      FROM public.business_action_proof p JOIN public.business_action a ON a.id=p.action_id AND a.tenant_id=p.tenant_id
      JOIN public.identity_users u ON u.tenant_id=p.tenant_id
      JOIN public.commerce_file f ON f.id=p.file_id AND f.owner_id=p.owner_id AND f.tenant_id=p.tenant_id
      JOIN public.commerce_chunk c ON c.file_id=f.id AND c.owner_id=p.owner_id AND c.tenant_id=p.tenant_id
      WHERE p.action_id=aid AND p.version=v AND f.state='ready' AND f.purpose='document'
          AND f.size_bytes=p.size_bytes AND f.received_bytes=f.size_bytes AND {access}
      ORDER BY c.index LIMIT 11 FOR SHARE OF f
      $$""")
    op.execute("REVOKE ALL ON FUNCTION public.qxb_action_proof(text,integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.qxb_action_proof(text,integer) TO qxb_runtime")


def downgrade() -> None:
    """已产生附件或转派记录则拒绝销毁审计信息。"""
    op.execute("SET LOCAL row_security = off")
    op.execute(
        "LOCK TABLE business_action, business_action_event, business_action_proof IN ACCESS EXCLUSIVE MODE"
    )
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(SELECT 1 FROM business_action_proof)
        OR EXISTS(SELECT 1 FROM business_action_event WHERE operation='reassign')""")
    ):
        raise RuntimeError("已有交接或附件记录，请保留结构并回滚应用")
    op.execute("DROP FUNCTION public.qxb_action_proof(text,integer)")
    op.drop_table("business_action_proof")
    op.execute("DROP POLICY transfer_append ON business_action_event")
    op.execute("REVOKE UPDATE (assignee_id) ON business_action FROM qxb_runtime")
    op.execute("DROP TRIGGER transfer_guard ON business_action")
    op.execute("DROP FUNCTION public.qxb_transfer_guard()")
    op.drop_constraint("ck_transfer_pair", "business_action_event", type_="check")
    op.drop_column("business_action_event", "new_assignee_id")
    op.drop_column("business_action_event", "previous_assignee_id")
