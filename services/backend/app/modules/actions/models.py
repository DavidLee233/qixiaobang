"""行动当前投影与追加式执行历史。保留独立履约记录，不复制原始决策或私聊。"""

from datetime import date, datetime

from sqlalchemy import DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base


class Action(Base):
    """一条获批事项版本可产生多项行动。初始指纹不随延期而改变，避免二次派工。"""

    __tablename__ = "business_action"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_action_scope"),
        UniqueConstraint("tenant_id", "intent", name="uq_action_intent"),
        Index("ix_action_dispatcher", "tenant_id", "dispatcher_id", "updated_at"),
        Index("ix_action_assignee", "tenant_id", "assignee_id", "updated_at"),
        Index("ix_action_matter", "tenant_id", "matter_id", "matter_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    # 跨模块只存逻辑引用。事项作者撤回、修订或注销不应替他人取消履约；
    # 这两个字段不能兑换读取某张决策卡的权限。
    matter_id: Mapped[str] = mapped_column(String(36))
    matter_version: Mapped[int]
    dispatcher_id: Mapped[str] = mapped_column(String(36))
    assignee_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(100))
    criteria: Mapped[str] = mapped_column(String(2000))
    intent: Mapped[str] = mapped_column(String(64))
    due_date: Mapped[date]
    status: Mapped[str] = mapped_column(String(20))
    progress: Mapped[int]
    version: Mapped[int] = mapped_column()
    # 状态机负责递增；UPDATE 仍须带旧版本条件。这样即使测试库不支持
    # FOR UPDATE，两个设备也不能在同一历史版本上分别提交成功。
    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ActionEvent(Base):
    """以操作前版本做比较，以操作后版本做主键。凭证只写在提交事件，退回后保留原件。"""

    __tablename__ = "business_action_event"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "action_id"],
            ["business_action.tenant_id", "business_action.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "actor_id", "request_key", name="uq_action_request"),
    )
    action_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    actor_id: Mapped[str] = mapped_column(String(36))
    operation: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    progress: Mapped[int]
    due_date: Mapped[date]
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    note: Mapped[str] = mapped_column(String(2000))
    evidence: Mapped[str | None] = mapped_column(String(2000))
    # 仅转派事件有前后负责人；不反推旧记录，避免给历史事件标错负责人。
    previous_assignee_id: Mapped[str | None] = mapped_column(String(36))
    new_assignee_id: Mapped[str | None] = mapped_column(String(36))
    request_key: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(String(64))


class ActionProof(Base):
    """附件与某次提交绑定，不与行动当前版本绑定。独立行权限避免接手人看到旧文件名。

    原件仍按上传者的配额管理；删除后留存提交时的摘要作为审计依据，不保留字节副本。
    """

    __tablename__ = "business_action_proof"
    __table_args__ = (
        ForeignKeyConstraint(
            ["action_id", "version"],
            ["business_action_event.action_id", "business_action_event.version"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "action_id"],
            ["business_action.tenant_id", "business_action.id"],
            ondelete="CASCADE",
        ),
    )
    action_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36))
    owner_id: Mapped[str] = mapped_column(String(36))
    file_id: Mapped[str] = mapped_column(String(36))
    name: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
