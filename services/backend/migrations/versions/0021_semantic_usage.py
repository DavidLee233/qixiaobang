"""为原账本追加独立request计量；保留旧费用、账号和冻结路由。"""

from alembic import op
from sqlalchemy import BigInteger, Column, inspect

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "request_count" not in {c["name"] for c in inspect(bind).get_columns("task_usage_charge")}:
        op.add_column("task_usage_charge", Column("request_count", BigInteger(), nullable=True))
    # 早期空库迁移引用当前ORM，约束可能已经包含request；统一替换单位约束。
    for constraint in inspect(bind).get_check_constraints("task_usage_charge"):
        if "unit" in constraint["sqltext"] and "audio_ms" in constraint["sqltext"]:
            op.drop_constraint(constraint["name"], "task_usage_charge", type_="check")
    op.create_check_constraint(
        "ck_task_usage_unit", "task_usage_charge", "unit IN ('token','audio_ms','request')"
    )
    op.execute("GRANT UPDATE(request_count) ON task_usage_charge TO qxb_runtime")


def downgrade() -> None:
    if (
        op.get_bind()
        .exec_driver_sql("SELECT EXISTS(SELECT 1 FROM task_usage_charge WHERE unit='request')")
        .scalar()
    ):
        raise RuntimeError("request usage exists; refusing destructive downgrade")
    op.drop_constraint("ck_task_usage_unit", "task_usage_charge", type_="check")
    op.create_check_constraint("ck_task_usage_unit", "task_usage_charge", "unit IN ('token','audio_ms')")
    op.drop_column("task_usage_charge", "request_count")
