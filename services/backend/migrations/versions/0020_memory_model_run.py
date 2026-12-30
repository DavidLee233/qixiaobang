"""追加逐候选明确授权的模型提取意图，保留全部已有候选、账本和配置。

复合外键绑定本人候选，强制RLS及最小列权限保护权属和发送事实。不创建模型
任务、不读取Key或更改任何出站开关。非空降级拒绝丢失收费/取消幂等证据。
"""

from alembic import op
from sqlalchemy import inspect
from app.modules.memory_candidates.models import MemoryModelRun

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 早期迁移用ORM定义创建表，空库可能已带此约束；旧库则在这里无损追加。
    names = {item["name"] for item in inspect(op.get_bind()).get_unique_constraints("memory_candidate")}
    if "uq_memory_candidate_identity" not in names:
        op.create_unique_constraint(
            "uq_memory_candidate_identity", "memory_candidate", ["id", "tenant_id", "owner_id"]
        )
    MemoryModelRun.__table__.create(op.get_bind())
    op.execute("ALTER TABLE memory_model_run ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE memory_model_run FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON memory_model_run FROM PUBLIC, qxb_runtime")
    scope = "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true) AND owner_id<>''"
    op.execute(f"CREATE POLICY scoped ON memory_model_run USING ({scope}) WITH CHECK ({scope})")
    op.execute("GRANT SELECT,INSERT ON memory_model_run TO qxb_runtime")
    op.execute(
        "GRANT UPDATE(status,version,lease_token,lease_until,dispatched,usage_state,error_code) ON memory_model_run TO qxb_runtime"
    )


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM memory_model_run)").scalar():
        raise RuntimeError("memory model records exist; refusing destructive downgrade")
    MemoryModelRun.__table__.drop(op.get_bind())
    op.drop_constraint("uq_memory_candidate_identity", "memory_candidate", type_="unique")
