"""集中迁移装配：仅迁移账号拥有 DDL，运行账号不承担建表。"""

import os
from alembic import context
from sqlalchemy import create_engine
from app.core import Base
import app.identity
import app.modules.matters.models  # noqa: F401  # 经营事项、决定快照及私有来源关系。
import app.modules.actions.models  # noqa: F401  # 经营行动与执行历史。
import app.modules.reviews.models  # noqa: F401  # 经营复盘、经验确认版本。
import app.modules.lessons.models  # noqa: F401  # 独立授权的企业经验、部门与复用记录。
import app.modules.summaries.models  # noqa: F401  # 同一批准版本的整体评价。
import app.modules.metrics.models  # noqa: F401  # 企业指标与本人草稿关联。
import app.modules.identity.contact_models  # noqa: F401
import app.modules.workspace.models
import app.modules.commerce.models
import app.modules.model_admin.models
import app.modules.chat.models
import app.modules.knowledge.models
import app.modules.usage_review.models
import app.modules.memory_candidates.models
import app.modules.capability_admin.models
import app.modules.task_execution.models
import app.modules.task_usage.models
import app.modules.intelligence_auto.models
import app.modules.semantic_admin.models  # noqa: F401  # 显式注册平台语义配置元数据。
import app.modules.evidence_admin.models  # noqa: F401  # 独立的外部资料草稿与发布策略。
import app.modules.semantic_memory.models  # noqa: F401  # 显式注册运行与派生向量元数据。
import app.modules.notification_delivery.models  # noqa: F401  # 本人设备/投递/回执元数据。
import app.modules.document_preview.models  # noqa: F401  # 确认入库来源账据，不自动解析旧文件。

target_metadata = Base.metadata
with create_engine(os.environ["DATABASE_URL"]).connect() as connection:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()
