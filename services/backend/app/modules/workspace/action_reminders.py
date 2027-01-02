"""行动到期提醒专用站内收件箱。复用个人通知和注销清理，不写设备投递、个人记忆或企业资料。"""

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from .infrastructure import Repository
from .models import Notification

KIND = "action_deadline"
TITLES = {
    "upcoming": "有行动明天到期，请到行动中心核对",
    "today": "有行动今天到期，请到行动中心核对",
    "overdue": "有行动已逾期，请到行动中心核对",
}


class ReminderInbox:
    """仅接受去重编号和阶段，不接受行动正文或任意通知文案。

    由行动端口在当前收件人的事务内调用。先锁本人工作区，再核实行动与在职身份；
    与前台已读、撤回同意、注销互斥。只在事务结束时一起提交，失败不消费去重键。
    """

    kind: str
    expired_title: str
    titles: dict[str, str]
    stage_field: str

    def __init__(self, session: Session, actor: Principal):
        self.session = session
        self.store = Repository(session, actor.tenant_id, actor.user_id)
        self.scope = (
            Notification.tenant_id == actor.tenant_id,
            Notification.owner_id == actor.user_id,
            Notification.data["kind"].as_string() == self.kind,
        )

    def has_active(self) -> bool:
        """即便已无可见行动，也要回收本人此前收到的提醒。预查不能用于授予写入权限。"""
        return (
            self.session.scalar(
                select(Notification.id).where(*self.scope, Notification.status == "active").limit(1)
            )
            is not None
        )

    def lock_and_check(self) -> bool:
        """沿用工作区的同意和注销规则；禁止新增时仍允许清除旧提醒的阶段信息。"""
        consent, deletion = self.store.lock_processing_state()
        return deletion is None and (consent is None or consent.status == "active")

    def reconcile(self, desired: Mapping[str, str]) -> int:
        """维护当前有效集，返回本轮新增条数。重复调度不覆盖阅读时间，不复活已失效记录。

        过期、转派、延期或失权后，旧提醒只留失效提示和原阅读事实，不伪造已读。
        失效行的主键同时充当去重凭据：同截止日、同阶段转回本人也不重复打扰。
        主体注销清空 JSON 后不再匹配本端口，不能回填任何已清理内容。
        """
        active = self.session.scalars(
            select(Notification).where(*self.scope, Notification.status == "active")
        ).all()
        missing = set(desired)
        for row in active:
            if row.id in desired:
                missing.discard(row.id)
            else:
                self.store.change(
                    "Notification",
                    row.id,
                    row.version,
                    {"kind": self.kind, "title": self.expired_title, "read_at": row.data.get("read_at")},
                    "cancelled",
                )

        # 仅检查可能新建的键，不扫描全部历史。锁住本人作用域后按批查重，通知主键兜底。
        pending = sorted(missing)
        for offset in range(0, len(pending), 400):
            previous = select(Notification.id).where(
                Notification.tenant_id == self.store.tenant_id,
                Notification.owner_id == self.store.owner_id,
                Notification.id.in_(pending[offset : offset + 400]),
            )
            missing.difference_update(self.session.scalars(previous))
        for identifier in sorted(missing):
            stage = desired[identifier]
            self.store.add(
                "Notification",
                {"kind": self.kind, self.stage_field: stage, "title": self.titles[stage], "read_at": None},
                id=identifier,
            )
        return len(missing)


class ActionReminderInbox(ReminderInbox):
    kind = KIND
    stage_field = "deadline"
    expired_title = "行动提醒已失效"
    titles = TITLES


class MetricReminderInbox(ReminderInbox):
    """不存具体数值、名称、来源或跳转令牌。必须回指标中心重新鉴权。"""

    kind = "metric_risk"
    stage_field = "risk"
    expired_title = "指标提醒已失效"
    titles = {
        "critical": "经营指标达到重大风险阈值，请到指标中心核对",
        "warning": "经营指标偏离目标，请到指标中心核对",
    }
