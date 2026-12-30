"""增量建立可信音频时长证据；不扫描原文件、不改账号/数据/预算或真实开关。

新表强制双权属RLS，最小SELECT/INSERT权限；旧音频按需由worker事务外检查，
不在迁移期间读文件。非空回滚拒绝丢证据，未来打包前须做旧数据升级演练。
"""

from alembic import op
from app.modules.commerce.models import AudioProbe

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    AudioProbe.__table__.create(op.get_bind())
    op.execute("ALTER TABLE commerce_audio_probe ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE commerce_audio_probe FORCE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON commerce_audio_probe FROM PUBLIC, qxb_runtime")
    op.execute(
        "CREATE POLICY scoped ON commerce_audio_probe USING ("
        "tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true)) "
        "WITH CHECK (tenant_id=current_setting('qxb.tenant',true) AND owner_id=current_setting('qxb.user',true))"
    )
    op.execute("GRANT SELECT,INSERT ON commerce_audio_probe TO qxb_runtime")


def downgrade() -> None:
    if op.get_bind().exec_driver_sql("SELECT EXISTS(SELECT 1 FROM commerce_audio_probe)").scalar():
        raise RuntimeError("audio validation evidence exists; refusing destructive downgrade")
    AudioProbe.__table__.drop(op.get_bind())
