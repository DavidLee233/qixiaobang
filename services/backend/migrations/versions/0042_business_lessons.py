"""0042 企业经验独立授权。空表增量升级，禁止用私人记忆或历史复盘自动填充。"""

from alembic import op
import sqlalchemy as sa

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

# 固化当前 PostgreSQL 表结构，后续业务模型变化不影响历史迁移重放。
DDL = """
CREATE TABLE lesson_department (
    tenant_id VARCHAR(36) NOT NULL,
    user_id VARCHAR(36) NOT NULL,
    department VARCHAR(40) NOT NULL,
    version INTEGER NOT NULL,
    assigned_by VARCHAR(36) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (tenant_id, user_id), CHECK (version > 0)
);
CREATE INDEX ix_lesson_department ON lesson_department (tenant_id, department);
CREATE TABLE business_lesson (
    id VARCHAR(36) NOT NULL,
    tenant_id VARCHAR(36) NOT NULL,
    owner_id VARCHAR(36) NOT NULL,
    action_id VARCHAR(36) NOT NULL,
    review_version INTEGER NOT NULL,
    active_action VARCHAR(36),
    title VARCHAR(100) NOT NULL,
    lesson VARCHAR(1000) NOT NULL,
    conditions VARCHAR(1000) NOT NULL,
    department VARCHAR(40) NOT NULL,
    valid_until DATE NOT NULL,
    version INTEGER NOT NULL,
    status VARCHAR(16) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CHECK (review_version > 0 AND version > 0 AND status IN ('pending','published','rejected','revoked')),
    CHECK ((status IN ('pending','published')) = (active_action IS NOT NULL)),
    CHECK (active_action IS NULL OR active_action = action_id),
    CONSTRAINT uq_lesson_scope UNIQUE (tenant_id, id),
    CONSTRAINT uq_lesson_active UNIQUE (tenant_id, active_action, department)
);
CREATE INDEX ix_lesson_library ON business_lesson (tenant_id, status, department, valid_until);
CREATE INDEX ix_lesson_mine ON business_lesson (tenant_id, owner_id, updated_at);
CREATE TABLE lesson_event (
    id VARCHAR(36) NOT NULL,
    tenant_id VARCHAR(36) NOT NULL,
    actor_id VARCHAR(36) NOT NULL,
    lesson_id VARCHAR(36) NOT NULL,
    used_lesson VARCHAR(36),
    operation VARCHAR(12) NOT NULL,
    version INTEGER NOT NULL,
    note VARCHAR(500) NOT NULL,
    request_key VARCHAR(100) NOT NULL,
    digest VARCHAR(64) NOT NULL,
    at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, lesson_id) REFERENCES business_lesson (tenant_id, id) ON DELETE CASCADE,
    CHECK (operation IN ('submit','approve','reject','revoke','reuse')),
    CHECK ((operation='reuse')=(used_lesson IS NOT NULL)),
    CHECK (used_lesson IS NULL OR used_lesson=lesson_id),
    CONSTRAINT uq_lesson_request UNIQUE (tenant_id, actor_id, request_key),
    CONSTRAINT uq_lesson_once UNIQUE (tenant_id, actor_id, used_lesson),
    CONSTRAINT uq_lesson_event UNIQUE (tenant_id, lesson_id, id)
);
CREATE INDEX ix_lesson_history ON lesson_event (tenant_id, lesson_id, version);
CREATE TABLE lesson_use_mark (
    id VARCHAR(36) NOT NULL,
    tenant_id VARCHAR(36) NOT NULL,
    lesson_id VARCHAR(36) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tenant_id, lesson_id, id) REFERENCES lesson_event (tenant_id, lesson_id, id) ON DELETE CASCADE
);
CREATE INDEX ix_lesson_count ON lesson_use_mark (tenant_id, lesson_id);
"""
TABLES = ("lesson_department", "business_lesson", "lesson_event", "lesson_use_mark")


def upgrade() -> None:
    for statement in DDL.strip().rstrip(";").split(";"):
        op.execute(statement)
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {table} FROM qxb_runtime")
        op.execute(f"GRANT SELECT,INSERT,DELETE ON {table} TO qxb_runtime")
    # 审核只能推进状态，不能替换已获授权的正文、租户和部门。事件和匿名标记不授予更新。
    op.execute("GRANT UPDATE (status,active_action,version,updated_at) ON business_lesson TO qxb_runtime")
    op.execute("GRANT UPDATE (department,version,assigned_by,updated_at) ON lesson_department TO qxb_runtime")
    tenant = "current_setting('qxb.tenant',true)"
    uid = "current_setting('qxb.user',true)"
    role = "current_setting('qxb.role',true)"
    scope = f"tenant_id={tenant}"
    member = f"""{scope} AND EXISTS (SELECT 1 FROM identity_users u WHERE u.id={uid}
        AND u.tenant_id={tenant} AND u.active AND u.role={role})"""
    admin = f"({member} AND {role}='admin')"
    cleanup = f"""{scope} AND EXISTS (SELECT 1 FROM workspace_deletion_request d
        WHERE d.tenant_id={tenant} AND d.owner_id={uid} AND d.data->>'access_revoked'='true')"""
    op.execute(f"""CREATE POLICY dept_read ON lesson_department FOR SELECT
        USING ({member} AND (user_id={uid} OR {role}='admin'))""")
    assign = f"""{admin} AND assigned_by={uid} AND EXISTS (SELECT 1 FROM identity_users u
        WHERE u.id=lesson_department.user_id AND u.active AND u.tenant_id={tenant})"""
    op.execute(f"CREATE POLICY dept_add ON lesson_department FOR INSERT WITH CHECK ({assign})")
    op.execute(
        f"CREATE POLICY dept_move ON lesson_department FOR UPDATE USING ({admin}) WITH CHECK ({assign})"
    )

    audience = f"""(department='' OR EXISTS (SELECT 1 FROM lesson_department d
        WHERE d.tenant_id={tenant} AND d.user_id={uid} AND d.department=business_lesson.department))"""
    op.execute(f"""CREATE POLICY lesson_read ON business_lesson FOR SELECT USING (
        {member} AND (owner_id={uid} OR {role}='admin' OR
        (status='published' AND valid_until >= (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date AND {audience})))""")
    op.execute(f"""CREATE POLICY lesson_add ON business_lesson FOR INSERT WITH CHECK (
        {admin} AND owner_id={uid} AND version=1 AND status='pending'
        AND valid_until >= (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date
        AND EXISTS (SELECT 1 FROM business_review r WHERE r.tenant_id={tenant}
          AND r.owner_id={uid} AND r.action_id=business_lesson.action_id AND r.status='confirmed'
          AND r.version=business_lesson.review_version AND (r.data->>'valid_until')::date=business_lesson.valid_until))""")
    op.execute(f"""CREATE POLICY lesson_decide ON business_lesson FOR UPDATE USING (
        {member} AND status IN ('pending','published') AND (owner_id={uid} OR {role}='admin')
        AND valid_until >= (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date)
        WITH CHECK ({member} AND ((status='revoked' AND (owner_id={uid} OR {role}='admin'))
            OR (status IN ('published','rejected') AND {role}='admin' AND owner_id<>{uid})))""")
    # 行策略分别检查旧行、目标行，单靠这两项无法约束二者的配对。
    # 仅允许待审转批准/驳回/撤销，已发布只能撤销；同一操作必须只推进一个版本。
    op.execute("""CREATE FUNCTION qxb_lesson_transition() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.version <> OLD.version + 1 OR NOT (
              (OLD.status = 'pending' AND NEW.status IN ('published','rejected','revoked'))
              OR (OLD.status = 'published' AND NEW.status = 'revoked')
          ) THEN
            RAISE EXCEPTION 'invalid lesson transition' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END;
        $$""")
    op.execute("""CREATE TRIGGER check_lesson_transition BEFORE UPDATE ON business_lesson
        FOR EACH ROW EXECUTE FUNCTION qxb_lesson_transition()""")

    # 审核意见仅管理者及申请人可见；用途只对本人可见。其他人只按匿名标记汇总。
    op.execute(f"""CREATE POLICY lesson_event_read ON lesson_event FOR SELECT USING (
        {member} AND (actor_id={uid} OR (operation<>'reuse' AND ({role}='admin' OR EXISTS (
          SELECT 1 FROM business_lesson l WHERE l.tenant_id={tenant} AND l.id=lesson_event.lesson_id
          AND l.owner_id={uid})))))""")
    op.execute(f"""CREATE POLICY lesson_event_add ON lesson_event FOR INSERT WITH CHECK (
        {member} AND actor_id={uid} AND EXISTS (SELECT 1 FROM business_lesson
          WHERE business_lesson.tenant_id={tenant} AND business_lesson.id=lesson_event.lesson_id
          AND business_lesson.version=lesson_event.version AND (
          (operation='reuse' AND status='published' AND valid_until >= (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date AND {audience})
          OR (operation='submit' AND owner_id={uid} AND status='pending')
          OR (operation='revoke' AND status='revoked' AND (owner_id={uid} OR {role}='admin'))
          OR (owner_id<>{uid} AND {role}='admin' AND (
            (operation='approve' AND status='published') OR
            (operation='reject' AND status='rejected'))))))""")
    op.execute(f"""CREATE POLICY lesson_mark_read ON lesson_use_mark FOR SELECT USING (
        {scope} AND EXISTS (SELECT 1 FROM business_lesson l WHERE l.tenant_id={tenant}
        AND l.id=lesson_use_mark.lesson_id))""")
    op.execute(f"""CREATE POLICY lesson_mark_insert ON lesson_use_mark FOR INSERT WITH CHECK (
        {member} AND EXISTS (SELECT 1 FROM lesson_event e WHERE e.tenant_id={tenant}
          AND e.id=lesson_use_mark.id AND e.used_lesson=lesson_use_mark.lesson_id AND e.actor_id={uid}))""")
    # 只有本人注销事务可删除；删除共享版或用途时由复合外键级联清掉匿名标记。
    for table, owner in (
        ("business_lesson", "owner_id"),
        ("lesson_department", "user_id"),
        ("lesson_event", "actor_id"),
    ):
        where = f"{cleanup} AND {owner}={uid}"
        op.execute(f"CREATE POLICY cleanup_read ON {table} FOR SELECT USING ({where})")
        op.execute(f"CREATE POLICY cleanup_delete ON {table} FOR DELETE USING ({where})")


def downgrade() -> None:
    """有记录时仅回退应用，不自动销毁部门或共享授权。"""
    op.execute("SET LOCAL row_security = off")
    for table in reversed(TABLES):
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS(SELECT 1 FROM {table})")):
            raise RuntimeError("已有企业经验或授权记录，请保留表并回退应用")
        op.drop_table(table)
    op.execute("DROP FUNCTION qxb_lesson_transition()")
