"""商业用例与事务协调。

调用者必须提供已开启事务的 Session，本层只 flush，绝不 commit。所有私有查询
显式携带 tenant_id+owner_id；聚合写先锁账户，随后锁额度/预算/文件。唯一请求键
在账户锁内检查并记录输入指纹，网络重试不会重复扣减或发放。下单只建待支付单，
受信沙盒验单和恢复由独立 payments 用例处理。
"""

import hashlib
import json
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from typing import Callable, Any

from sqlalchemy import delete, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.core import Principal
from .domain import CommerceError, aware, now, positive
from .config import sandbox_enabled
from .models import (
    Account,
    Allocation,
    Batch,
    Budget,
    Chunk,
    Ledger,
    Operation,
    Order,
    PrivateFile,
    Product,
    Referral,
    ReferralCode,
    Subscription,
)
from .storage import FileStore
from .refunds import order_amounts, refund_sum

CHUNK_BYTES = 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024
EXPANSION_POINTS = 100
EXPANSION_BYTES = 1024 * 1024 * 1024


def get_avatar_metadata(session: Session, actor: Principal, file_id: str) -> dict[str, Any]:
    """workspace 公开端口：验证当前用户私有、已确认且用途为 avatar 的文件。

    与资料更新共用调用者事务并持账户锁，防止验证与资料写入间文件被并发删除。
    只返回显示所需元数据，不返回 NAS 定位；展示通过受鉴权下载 API。删除头像
    文件后引用方应按下载404展示默认头像，跨模块不直接操作 commerce ORM。
    """
    svc = Commerce(session, actor)
    svc._account()
    file = svc._owned(PrivateFile, file_id)
    if file.state != "ready" or file.purpose != "avatar":
        raise CommerceError("INVALID_AVATAR", 422)
    return record(file, "id name purpose size_bytes state")


def validate_avatar(session: Session, actor: Principal, file_id: str) -> None:
    """供 workspace 在资料更新同一事务内调用；失败抛 CommerceError 回滚。"""
    get_avatar_metadata(session, actor, file_id)


def prepare_cleanup(session: Session, actor: Principal) -> None:
    """为维护调度准备本人过期资源的回收意图，不领取推荐奖励或操作文件卷。

    在调用者已有 tenant/user 事务上下文内锁定本人账户，标记过期上传并释放
    过期预算；只 flush，不 commit。调用方必须提交本事务后，另开事务调用
    cleanup_files 完成物理删除及文件容量释放。重复准备不会重复释放预算；
    异常或调用方回滚会撤销本次全部数据库变更，不产生外部处理副作用。
    """
    svc = Commerce(session, actor)
    svc._reap(svc._account())


def cleanup_files(session: Session, actor: Principal) -> dict[str, Any]:
    """workspace 维护任务公开清理端口，只处理本人已有清理意图，不提交事务。

    必须先在上一事务提交 Commerce.remove 或 prepare_cleanup 产生的清理意图，再用
    新事务调用。只清理当前 tenant/user 已删除或过期文件及无引用分片，不删除
    活跃文件。失败可重试，调用方记录维护任务审计。CLI 已封装两阶段流程；
    不得在同一事务把活跃文件改成删除态后立即清理，以免回滚恢复缺失分片的文件。
    """
    return Commerce(session, actor).cleanup()


def record(row: Any, fields: str) -> dict[str, Any]:
    """只返回明确白名单字段，避免二进制内容或内部审计信息意外泄露。"""
    result = {}
    for field in fields.split():
        value = getattr(row, field)
        result[field] = value.isoformat() if isinstance(value, datetime) else value
    return result


class Commerce:
    """一个已认证用户的业务作用域，request_id 仅用于追踪，不作为授权依据。"""

    def __init__(self, session: Session, actor: Principal, request_id: str = "internal"):
        self.s = session
        self.actor = actor
        self.request_id = request_id[:100]

    def _scope(self, model: Any) -> tuple[Any, ...]:
        return (model.tenant_id == self.actor.tenant_id, model.owner_id == self.actor.user_id)

    def _account(self, owner_id: str | None = None) -> Account:
        """ON CONFLICT 处理首次并发建账，之后行锁一直持有至外层事务结束。

        SQLite 分支仅供本地结构/顺序单测；它不能证明 PostgreSQL 行锁或并发正确。
        """
        owner = owner_id or self.actor.user_id
        insert = sqlite_insert if self.s.get_bind().dialect.name == "sqlite" else pg_insert
        self.s.execute(
            insert(Account).values(tenant_id=self.actor.tenant_id, owner_id=owner).on_conflict_do_nothing()
        )
        return self.s.scalars(
            select(Account)
            .where(Account.tenant_id == self.actor.tenant_id, Account.owner_id == owner)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()

    def _owned(self, model: Any, identifier: str) -> Any:
        # 行锁保护的是数据库里的最新记录，不会自动替换 Session 已缓存的对象。
        # 等待账户锁期间可能已跨期发放或预留。退款必须按锁后的 next_cycle 逐期
        # 撤销、按实际可用额冲销；结算同样不能按旧预算状态重复释放或消费。
        row = self.s.scalars(
            select(model)
            .where(*self._scope(model), model.id == identifier)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if row is None:
            raise CommerceError("NOT_FOUND", 404)
        return row

    def _run(
        self,
        key: str,
        command: str,
        payload: dict[str, Any],
        action: Callable[[Account], dict[str, Any]],
        *,
        reason: str = "",
        executor: str | None = None,
        reap: bool = True,
        claim_rewards: bool = True,
    ) -> dict[str, Any]:
        """输入不一致的重复 key 必须拒绝；失败不保存半个结果，交由外层回滚。

        默认交易沿用过期回收与本人领奖；维护清理显式关闭两项，避免操作文件时
        附带发放权益。两个开关仅由内部用例/CLI控制，不接受HTTP客户端输入。
        成功审计只追加；已完成同键先重放结果，不重跑动作或删除旧Operation。
        """
        if not key or len(key) > 100:
            raise CommerceError("INVALID_IDEMPOTENCY_KEY", 422)
        # 周期号和订单号可从本人列表看到。避免外部幂等键提前占用内部结案凭证。
        if key.startswith(("expiry:", "referral:")) or (
            key.startswith(("cycle:", "payment:")) and command not in {"sandbox_cycle", "sandbox_payment"}
        ):
            raise CommerceError("INVALID_IDEMPOTENCY_KEY", 422)
        account = self._account()
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        old = self.s.get(Operation, (self.actor.tenant_id, self.actor.user_id, key))
        if old:
            if old.command != command or old.fingerprint != digest:
                raise CommerceError("IDEMPOTENCY_CONFLICT")
            return old.result
        if reap:
            self._reap(account)
        if claim_rewards:
            self._claim_rewards()
        result = action(account)
        self.s.add(
            Operation(
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
                key=key,
                command=command,
                fingerprint=digest,
                result=result,
                actor_id=executor or self.actor.user_id,
                request_id=self.request_id,
                reason=reason,
            )
        )
        self.s.flush()
        return result

    def _ledger(
        self, key: str, kind: str, amount: int, source: str, reference: str, owner: str | None = None
    ) -> None:
        self.s.add(
            Ledger(
                tenant_id=self.actor.tenant_id,
                owner_id=owner or self.actor.user_id,
                operation_key=key,
                kind=kind,
                amount=amount,
                source=source,
                reference_id=reference,
                request_id=self.request_id,
            )
        )

    def _batches(self) -> list[Batch]:
        """先使用即将过期的批次；已过期的未消费额度不再可用，历史仍保留。"""
        return list(
            self.s.scalars(
                select(Batch)
                .where(
                    *self._scope(Batch),
                    or_(Batch.expires_at.is_(None), Batch.expires_at > now()),
                    Batch.available > 0,
                )
                .order_by(Batch.expires_at.asc().nullslast(), Batch.created_at, Batch.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )

    def _take(self, amount: int, budget: Budget | None = None) -> None:
        batches = self._batches()
        if sum(b.available for b in batches) < amount:
            raise CommerceError("INSUFFICIENT_POINTS")
        remaining = amount
        for batch in batches:
            take = min(remaining, batch.available)
            batch.available -= take
            if budget:
                batch.reserved += take
                self.s.add(
                    Allocation(
                        budget_id=budget.id,
                        batch_id=batch.id,
                        tenant_id=self.actor.tenant_id,
                        owner_id=self.actor.user_id,
                        amount=take,
                    )
                )
            remaining -= take
            if remaining == 0:
                break

    def _finish(self, budget: Budget, actual: int, key: str, state: str) -> None:
        """从预留批次结算实际积分，余量回原批次；过期批次释放后仍不可消费。"""
        remaining = actual
        # 按预留时的到期顺序核销，而不是随机批次号。即使期间已过期也必须
        # 结清原预留。账户锁下同一查询锁定并刷新批次，避免逐条读取旧快照。
        allocations = self.s.execute(
            select(Allocation, Batch)
            .join(Batch, Batch.id == Allocation.batch_id)
            .where(Allocation.budget_id == budget.id, *self._scope(Allocation), *self._scope(Batch))
            .order_by(Batch.expires_at.asc().nullslast(), Batch.created_at, Batch.id)
            .with_for_update(of=Batch)
            .execution_options(populate_existing=True)
        )
        for allocation, batch in allocations:
            consumed = min(remaining, allocation.amount)
            batch.reserved -= allocation.amount
            batch.available += allocation.amount - consumed
            remaining -= consumed
        if remaining:
            raise CommerceError("INCOMPLETE_ALLOCATION")
        budget.state, budget.settled = state, actual
        if actual:
            self._ledger(key, "consume", actual, "usage", budget.id)
        if budget.amount > actual:
            self._ledger(key, "release", budget.amount - actual, "usage", budget.id)

    def _discard(self, account: Account, file: PrivateFile, state: str) -> None:
        """只写清理意图且保留占用；外层提交后 cleanup 才能实际删除字节。"""
        if file.state in {"uploading", "ready"}:
            file.state = state

    def _internal_key(self, prefix: str, identifier: str) -> str:
        """旧版可能已将内部键当成客户请求键，不能使旧账永久阻塞后续操作。

        在账户锁内识别既有冲突，不改历史流水；仅冲突时分配新的受保留键。
        幂等边界仍是同事务锁定的预算终态或推荐领奖标志，关联编号保持原值。
        """
        key = prefix + identifier
        if self.s.get(Operation, (self.actor.tenant_id, self.actor.user_id, key)):
            return prefix + uuid4().hex
        return key

    def _reap(self, account: Account) -> None:
        """按账户串行回收过期上传与预算；维护进程通过 prepare_cleanup 逐用户调用。

        使用数据库时间字段判定，失败整体回滚；不会先释放容量再留下可访问数据。
        """
        for file in self.s.scalars(
            select(PrivateFile)
            .where(
                *self._scope(PrivateFile), PrivateFile.state == "uploading", PrivateFile.expires_at <= now()
            )
            .with_for_update()
        ):
            self._discard(account, file, "expiry_cleanup")
        for budget in self.s.scalars(
            select(Budget)
            .where(*self._scope(Budget), Budget.state == "reserved", Budget.expires_at <= now())
            .with_for_update()
        ):
            self._finish(budget, 0, self._internal_key("expiry:", budget.id), "expired")
        self.s.flush()

    def cleanup(self) -> dict[str, Any]:
        """仅维护 CLI 的第二阶段调用；意图必须已在前一事务提交。

        已是删除态，即使文件删除后事务失败，该资源也不能下载，重跑会跳过缺失
        分片并完成数据库回收。孤儿扫描也受账户锁保护，不会删除并发上传中的文件。
        """
        account = self._account()
        store = FileStore(self.actor.tenant_id, self.actor.user_id)
        count = 0
        for file in self.s.scalars(
            select(PrivateFile)
            .where(*self._scope(PrivateFile), PrivateFile.state.in_(["deleting", "expiry_cleanup"]))
            .with_for_update()
        ):
            for chunk in self.s.scalars(select(Chunk).where(Chunk.file_id == file.id, *self._scope(Chunk))):
                store.remove(chunk.storage_key)
            self.s.execute(delete(Chunk).where(Chunk.file_id == file.id, *self._scope(Chunk)))
            if file.charged_as == "reserved":
                account.reserved_bytes -= file.size_bytes
            elif file.charged_as == "used":
                account.used_bytes -= file.size_bytes
            file.charged_as = "none"
            file.state = "expired" if file.state == "expiry_cleanup" else "deleted"
            count += 1
        self.s.flush()
        referenced = set(self.s.scalars(select(Chunk.storage_key).where(*self._scope(Chunk))))
        orphans = 0
        if store.directory.exists():
            for path in store.directory.iterdir():
                key = path.relative_to(store.root).as_posix()
                if path.is_file() and key not in referenced:
                    store.remove(key)
                    orphans += 1
        return {"cleaned_files": count, "orphan_chunks": orphans}

    def _claim_rewards(self) -> None:
        """只修改本人的额度；绑定方不跨 RLS 访问推荐人账户。

        主为 Referral 配双方只读/推荐人领取更新策略；唯一绑定、账户锁和 claimed
        同事务更新保证崩溃及重复请求不能多发。生产不处理沙盒待领奖。
        """
        if not sandbox_enabled():
            return
        rows = self.s.scalars(
            select(Referral)
            .where(
                Referral.inviter_tenant_id == self.actor.tenant_id,
                Referral.inviter_id == self.actor.user_id,
                Referral.reward_claimed.is_(False),
                Referral.reward > 0,
            )
            .with_for_update()
        )
        for referral in rows:
            batch = Batch(
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
                source="sandbox_referral",
                total=referral.reward,
                available=referral.reward,
            )
            self.s.add(batch)
            self.s.flush()
            self._ledger(
                self._internal_key("referral:", referral.id),
                "grant",
                referral.reward,
                "sandbox_referral",
                referral.id,
            )
            referral.reward_claimed = True
        self.s.flush()

    def summary(self) -> dict[str, Any]:
        from .entitlements import Entitlements

        # 断线或调度延迟后，读取本人余额时同事务推进到当期；历史过期额度不补发。
        # 此用例只处理明确沙盒方案，不改变真实订单、支付或原有永久扩容。
        Entitlements(self).advance()
        account = self._account()
        self._reap(account)
        self._claim_rewards()
        # 退满后原批次可能已截止，仍承载在途预留和历史消费；只刷新可用批次会
        # 漏掉这些行。余额和订阅都在同一账户锁内取当前值，不沿用锁前的对象。
        batches = list(
            self.s.scalars(select(Batch).where(*self._scope(Batch)).execution_options(populate_existing=True))
        )
        available = sum(b.available for b in self._batches())
        subscriptions = list(
            self.s.scalars(
                select(Subscription)
                .where(*self._scope(Subscription))
                .order_by(Subscription.created_at.desc())
                .execution_options(populate_existing=True)
            )
        )
        return {
            "available_points": available,
            "reserved_points": sum(b.reserved for b in batches),
            "consumed_points": sum(b.total - b.available - b.reserved for b in batches),
            "capacity_bytes": account.capacity_bytes,
            "used_bytes": account.used_bytes,
            "reserved_bytes": account.reserved_bytes,
            "sandbox": sandbox_enabled(),
            "subscriptions": [
                record(s, "id source expires_at") | {"active": aware(s.expires_at) > now()}
                for s in subscriptions
            ],
        }

    def grant(
        self, key: str, points: int, capacity_bytes: int, days: int, *, reason: str, executor: str
    ) -> dict[str, Any]:
        """仅维护 CLI 使用，HTTP 无入口。必须明确测试环境、执行人和原因。

        权益标记 sandbox_grant，不关联订单、不生成已付款状态。CLI 外层提交。
        """
        if not sandbox_enabled():
            raise CommerceError("SANDBOX_DISABLED", 403)
        if (
            not reason.strip()
            or not executor.strip()
            or min(points, capacity_bytes, days) < 0
            or max(points, capacity_bytes) > 2**60
            or days > 365
            or not (points or capacity_bytes or days)
        ):
            raise CommerceError("INVALID_GRANT", 422)

        def action(account: Account) -> dict[str, Any]:
            batch_id = None
            if points:
                batch = Batch(
                    tenant_id=self.actor.tenant_id,
                    owner_id=self.actor.user_id,
                    source="sandbox_grant",
                    total=points,
                    available=points,
                )
                self.s.add(batch)
                self.s.flush()
                batch_id = batch.id
                self._ledger(key, "grant", points, "sandbox_grant", batch.id)
            account.capacity_bytes += capacity_bytes
            if days:
                self.s.add(
                    Subscription(
                        tenant_id=self.actor.tenant_id,
                        owner_id=self.actor.user_id,
                        expires_at=now() + timedelta(days=days),
                    )
                )
            return {
                "batch_id": batch_id,
                "points": points,
                "capacity_bytes": capacity_bytes,
                "subscription_days": days,
                "sandbox": True,
            }

        return self._run(
            key,
            "sandbox_grant",
            {
                "points": points,
                "capacity_bytes": capacity_bytes,
                "days": days,
                "reason": reason,
                "executor": executor,
            },
            action,
            reason=reason,
            executor=executor,
        )

    def reserve(self, key: str, amount: int) -> dict[str, Any]:
        positive(amount)

        def action(account: Account) -> dict[str, Any]:
            budget = Budget(
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
                amount=amount,
                expires_at=now() + timedelta(hours=1),
            )
            self.s.add(budget)
            self.s.flush()
            self._take(amount, budget)
            self._ledger(key, "reserve", amount, "usage", budget.id)
            return record(budget, "id amount state expires_at")

        return self._run(key, "reserve", {"amount": amount}, action)

    def settle(self, key: str, budget_id: str, actual: int, *, release: bool = False) -> dict[str, Any]:
        if actual < 0:
            raise CommerceError("INVALID_AMOUNT", 422)

        def action(account: Account) -> dict[str, Any]:
            budget = self._owned(Budget, budget_id)
            if budget.state != "reserved":
                raise CommerceError("BUDGET_CLOSED")
            if actual > budget.amount or (release and actual != 0):
                raise CommerceError("OVER_BUDGET", 422)
            self._finish(budget, actual, key, "released" if release else "settled")
            return record(budget, "id state settled amount")

        return self._run(key, "release" if release else "settle", {"id": budget_id, "actual": actual}, action)

    def expand(self, key: str, units: int) -> dict[str, Any]:
        if units < 1 or units > 16:
            raise CommerceError("INVALID_UNITS", 422)

        def action(account: Account) -> dict[str, Any]:
            self._take(EXPANSION_POINTS * units)
            account.capacity_bytes += EXPANSION_BYTES * units
            self._ledger(key, "consume", EXPANSION_POINTS * units, "storage_expansion", key)
            return {
                "capacity_bytes": account.capacity_bytes,
                "added_bytes": EXPANSION_BYTES * units,
                "spent_points": EXPANSION_POINTS * units,
            }

        return self._run(key, "expand", {"units": units}, action)

    def products(self) -> list[dict[str, Any]]:
        if not sandbox_enabled():
            return []
        return [
            record(p, "id name version price_minor currency points months sandbox")
            for p in self.s.scalars(select(Product).where(Product.sandbox.is_(True)).order_by(Product.id))
        ]

    def order(self, key: str, product_id: str) -> dict[str, Any]:
        def action(account: Account) -> dict[str, Any]:
            product = self.s.get(Product, product_id)
            if not product or not sandbox_enabled() or not product.sandbox:
                raise CommerceError("PRODUCT_UNAVAILABLE", 404)
            order = Order(
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
                product_id=product.id,
                snapshot=record(product, "id name version price_minor currency points months sandbox"),
            )
            self.s.add(order)
            self.s.flush()
            return record(order, "id state snapshot created_at") | {"payment_available": False}

        return self._run(key, "order", {"product_id": product_id}, action)

    def billing_summary(
        self,
        *,
        kind: str | None = None,
        source: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> dict[str, Any]:
        """读取本人全部匹配订单的人民币金额快照，不使用列表的分页结果。

        count 包含待支付/取消等匹配订单。已付款订单按原价入账，逐笔冲减按
        退款号去重；撤权不改变金额，整退替代累计值，不再额外相加。
        时间范围仅指下单时间，不是支付/退款发生时间。其他状态不计金额。

        JSON 无金额类型约束：数据库间 JSON 强转对字符串、布尔和小数的行为
        不一致，因此流式读取状态、快照和逐笔合计，每批最多 256 行并在 Python 严格校验。
        不截断总行数、不加载 ORM 实体；内存与历史长度无关，读取耗时随行数增长。
        所有匹配订单（包括待支付）的币种必须为 CNY，快照非法则整体失败，
        不返回看似成功的部分总额，也不查询当前商品价格替代历史价格。

        单 SELECT 使用调用方事务的语句快照；显式 tenant/user 隔离配合生产 RLS。
        禁止自动 flush，不建账户、不领取奖励、不回收预算、不持写锁或提交。
        重复 GET 不产生业务写入；结果游标即使校验失败也会关闭。
        """
        if source:
            raise CommerceError("UNSUPPORTED_ORDER_SOURCE", 422)
        for boundary in (since, until):
            if boundary is not None and boundary.utcoffset() is None:
                raise CommerceError("INVALID_TIME_RANGE", 422)
        if since is not None and until is not None and since >= until:
            raise CommerceError("INVALID_TIME_RANGE", 422)
        query = select(Order.state, Order.snapshot, refund_sum()).where(*self._scope(Order))
        if kind:
            query = query.where(Order.state == kind)
        if since is not None:
            query = query.where(Order.created_at >= since.astimezone(timezone.utc))
        if until is not None:
            query = query.where(Order.created_at < until.astimezone(timezone.utc))

        paid = refunded = count = 0
        # yield_per 同时约束驱动游标与结果缓冲，避免 fetchall 或默认列表上限。
        with self.s.no_autoflush:
            rows = self.s.execute(query.execution_options(yield_per=256))
            try:
                for state, snapshot, total in rows:
                    amounts = order_amounts(state, snapshot, int(total))
                    count += 1
                    paid += amounts["paid_minor"]
                    refunded += amounts["refunded_minor"]
            finally:
                rows.close()
        return {
            "currency": "CNY",
            "paid_total_minor": paid,
            "refunded_total_minor": refunded,
            "net_total_minor": paid - refunded,
            "order_count": count,
        }

    def history(
        self,
        model: Any,
        *,
        kind: str | None = None,
        source: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """只允许内部固定模型；HTTP 层没有任意模型/字段输入。时间区间左闭右开。"""
        # 订单没有可筛选 source 列；拒绝非空值，避免与摘要形成静默失配。
        # 空字符串沿用客户端“全部”的约定，source 仅在流水/批次/订阅生效。
        if model is Order and source:
            raise CommerceError("UNSUPPORTED_ORDER_SOURCE", 422)
        fields = {
            Ledger: "id operation_key kind source amount reference_id request_id created_at",
            Batch: "id source total available reserved expires_at created_at",
            Order: "id state snapshot created_at",
            PrivateFile: "id name purpose size_bytes received_bytes chunk_bytes state expires_at created_at",
            Subscription: "id source expires_at created_at",
        }
        query = select(model).where(*self._scope(model))
        if kind:
            if model is Ledger:
                query = query.where(Ledger.kind == kind)
            elif model in (Order, PrivateFile):
                query = query.where(model.state == kind)
        if source and model in (Ledger, Batch, Subscription):
            query = query.where(model.source == source)
        if since:
            # 统一为 UTC 后再绑定参数：SQLite 不保留时区，直接传 +08:00 会偏移。
            # PostgreSQL timestamptz 同样接受 UTC，保证列表与金额摘要时间口径一致。
            query = query.where(model.created_at >= aware(since).astimezone(timezone.utc))
        if until:
            query = query.where(model.created_at < aware(until).astimezone(timezone.utc))
        page = query.order_by(model.created_at.desc(), model.id).offset(offset).limit(limit)
        if model is Order:
            # 同页一次读回历史金额，不按当前商品价格推算；不返回原始渠道凭证。
            return [
                record(row, fields[model]) | order_amounts(row.state, row.snapshot, int(total))
                for row, total in self.s.execute(
                    page.add_columns(refund_sum()).execution_options(populate_existing=True)
                )
            ]
        return [record(r, fields[model]) for r in self.s.scalars(page)]

    def referrals(self) -> dict[str, Any]:
        account = self._account()
        if self.s.get(ReferralCode, account.referral_code) is None:
            self.s.add(
                ReferralCode(
                    code=account.referral_code, tenant_id=self.actor.tenant_id, owner_id=self.actor.user_id
                )
            )
            self.s.flush()
        self._claim_rewards()
        rows = list(
            self.s.scalars(
                select(Referral)
                .where(
                    Referral.inviter_tenant_id == self.actor.tenant_id,
                    Referral.inviter_id == self.actor.user_id,
                )
                .order_by(Referral.created_at.desc())
            )
        )
        binding = self.s.scalar(
            select(Referral).where(
                Referral.tenant_id == self.actor.tenant_id, Referral.invitee_id == self.actor.user_id
            )
        )
        return {
            "code": account.referral_code,
            "bound": binding is not None,
            "total_count": len(rows),
            "total_reward_points": sum(r.reward for r in rows),
            "recent_30_days": [
                record(r, "id reward created_at")
                for r in rows
                if aware(r.created_at) >= now() - timedelta(days=30)
            ],
        }

    def bind(self, key: str, code: str) -> dict[str, Any]:
        # 事务局部上下文仅放行本次精确码；主 RLS 禁止读取其他人的码目录。
        if self.s.get_bind().dialect.name == "postgresql":
            self.s.execute(text("SELECT set_config('qxb.referral_code', :code, true)"), {"code": code})
        inviter = self.s.get(ReferralCode, code)
        if inviter is None:
            raise CommerceError("REFERRAL_NOT_FOUND", 404)
        if inviter.owner_id == self.actor.user_id:
            raise CommerceError("SELF_REFERRAL")

        def action(account: Account) -> dict[str, Any]:
            if self.s.scalar(
                select(Referral).where(
                    Referral.tenant_id == self.actor.tenant_id, Referral.invitee_id == self.actor.user_id
                )
            ):
                raise CommerceError("REFERRAL_ALREADY_BOUND")
            reward = 25 if sandbox_enabled() else 0
            referral = Referral(
                tenant_id=self.actor.tenant_id,
                invitee_id=self.actor.user_id,
                inviter_id=inviter.owner_id,
                inviter_tenant_id=inviter.tenant_id,
                reward=reward,
            )
            self.s.add(referral)
            self.s.flush()
            return {"id": referral.id, "bound": True, "reward_points": reward, "sandbox": sandbox_enabled()}

        return self._run(key, "bind", {"code": code}, action)

    def upload(self, key: str, name: str, purpose: str, size_bytes: int) -> dict[str, Any]:
        positive(size_bytes)
        if (
            size_bytes > MAX_FILE_BYTES
            or purpose not in {"avatar", "audio", "document"}
            or not name.strip()
            or len(name) > 255
        ):
            raise CommerceError("INVALID_FILE", 422)

        def action(account: Account) -> dict[str, Any]:
            if account.capacity_bytes - account.used_bytes - account.reserved_bytes < size_bytes:
                raise CommerceError("INSUFFICIENT_STORAGE")
            account.reserved_bytes += size_bytes
            file = PrivateFile(
                tenant_id=self.actor.tenant_id,
                owner_id=self.actor.user_id,
                name=name,
                purpose=purpose,
                size_bytes=size_bytes,
                expires_at=now() + timedelta(hours=24),
            )
            self.s.add(file)
            self.s.flush()
            return record(file, "id state size_bytes chunk_bytes expires_at")

        return self._run(key, "upload", {"name": name, "purpose": purpose, "size_bytes": size_bytes}, action)

    def chunks(self, file_id: str) -> dict[str, Any]:
        account = self._account()
        self._reap(account)
        file = self._owned(PrivateFile, file_id)
        indices = list(
            self.s.scalars(
                select(Chunk.index).where(Chunk.file_id == file_id, *self._scope(Chunk)).order_by(Chunk.index)
            )
        )
        return record(file, "id state received_bytes size_bytes chunk_bytes expires_at") | {
            "uploaded_chunks": indices
        }

    def put_chunk(self, file_id: str, index: int, content: bytes) -> dict[str, Any]:
        """相同分片的相同真实字节可重试，不同内容拒绝；所有写入受账户锁保护。"""
        account = self._account()
        self._reap(account)
        file = self._owned(PrivateFile, file_id)
        if file.state != "uploading":
            raise CommerceError("UPLOAD_CLOSED")
        expected = min(CHUNK_BYTES, file.size_bytes - index * CHUNK_BYTES)
        if index < 0 or expected <= 0 or len(content) != expected:
            raise CommerceError("INVALID_CHUNK", 422)
        previous = self.s.get(Chunk, (file_id, index))
        if previous:
            if FileStore(self.actor.tenant_id, self.actor.user_id).read(previous.storage_key) != content:
                raise CommerceError("CHUNK_CONFLICT")
        else:
            key = FileStore(self.actor.tenant_id, self.actor.user_id).write(content)
            self.s.add(
                Chunk(
                    file_id=file_id,
                    index=index,
                    tenant_id=self.actor.tenant_id,
                    owner_id=self.actor.user_id,
                    storage_key=key,
                    size_bytes=len(content),
                )
            )
            file.received_bytes += len(content)
        self.s.flush()
        return {"index": index, "received_bytes": file.received_bytes}

    def confirm(self, key: str, file_id: str) -> dict[str, Any]:
        def action(account: Account) -> dict[str, Any]:
            file = self._owned(PrivateFile, file_id)
            if file.state == "ready":
                return record(file, "id state size_bytes")
            if file.state != "uploading" or file.received_bytes != file.size_bytes:
                raise CommerceError("UPLOAD_INCOMPLETE")
            # 逐分片长度已验证且索引唯一，字节总和相等即代表全量到达。
            account.reserved_bytes -= file.size_bytes
            account.used_bytes += file.received_bytes
            file.state = "ready"
            file.charged_as = "used"
            return record(file, "id state size_bytes")

        return self._run(key, "confirm", {"id": file_id}, action)

    def download(self, file_id: str) -> list[str]:
        # 持账户锁至 HTTP 流完成，维护清理必须等待，返回分片定位而非聚合字节。
        self._account()
        file = self._owned(PrivateFile, file_id)
        if file.state != "ready":
            raise CommerceError("FILE_NOT_READY", 404)
        # 返回已授权不可变分片定位快照，入口每次最多读取一片。
        return list(
            self.s.scalars(
                select(Chunk.storage_key)
                .where(Chunk.file_id == file_id, *self._scope(Chunk))
                .order_by(Chunk.index)
            )
        )

    def remove(self, key: str, file_id: str) -> dict[str, Any]:
        def action(account: Account) -> dict[str, Any]:
            file = self._owned(PrivateFile, file_id)
            self._discard(account, file, "deleting")
            return {"id": file.id, "state": file.state}

        return self._run(key, "delete_file", {"id": file_id}, action)

    def list_ledger(self, **filters: Any) -> list[dict[str, Any]]:
        return self.history(Ledger, **filters)

    def list_batches(self, **filters: Any) -> list[dict[str, Any]]:
        return self.history(Batch, **filters)

    def list_orders(self, **filters: Any) -> list[dict[str, Any]]:
        return self.history(Order, **filters)

    def list_files(self, **filters: Any) -> list[dict[str, Any]]:
        return self.history(PrivateFile, **filters)

    def list_subscriptions(self, **filters: Any) -> list[dict[str, Any]]:
        return self.history(Subscription, **filters)
