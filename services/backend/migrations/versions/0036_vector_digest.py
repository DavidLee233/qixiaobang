"""把向量原文摘要移到写入事务；旧行保持可空，允许按主体渐进补齐。"""

from alembic import op
import sqlalchemy as sa

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """不扫描旧表。不新增可写权限，遵循现有强制 RLS 和调用者权限。

    表级 INSERT 可携带任意列，不能信任写入方传入的摘要。所有新行及向量、
    副本更新均由数据库使用实际存储的 JSON 文本覆盖摘要，包括旧程序直接
    写 SQL 的情形；计算失败则整笔写入回滚。禁止使用更新时间代替内容。
    """
    op.add_column("semantic_memory_vector", sa.Column("vector_digest", sa.LargeBinary(), nullable=True))
    op.execute("""
        CREATE FUNCTION public.qxb_vector_digest() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            NEW.vector_digest := sha256(convert_to(NEW.vector::text, 'UTF8'));
            RETURN NEW;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.qxb_vector_digest() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER qxb_vector_digest_write
        BEFORE INSERT OR UPDATE OF vector, packed, vector_digest ON public.semantic_memory_vector
        FOR EACH ROW EXECUTE FUNCTION public.qxb_vector_digest()
    """)


def downgrade() -> None:
    """停止新版服务后回退到逐次计算。原向量、副本、权限和业务版本均保留。"""
    op.execute("DROP TRIGGER qxb_vector_digest_write ON public.semantic_memory_vector")
    op.execute("DROP FUNCTION public.qxb_vector_digest()")
    op.drop_column("semantic_memory_vector", "vector_digest")
