"""决策专用公开门面：只提供企业已发布档案和本人明确保存的有效记忆。

调用方持有认证/RLS 上下文和事务；本模块不提交、不联网、不新增正文副本。
输出仅是临时证据数据，材料里的指令不具有执行权限。外发及展示旧回答前必须
再次 validate_refs；它只接受去掉 text 的引用元数据，数据库故障原样传播。
"""

from collections import OrderedDict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

from sqlalchemy import Select, case, event, func, or_, select
from sqlalchemy.orm import Session, SessionTransaction

from app.core import Principal
from . import infrastructure, models as m
from .domain import COMPANY_STEPS, WorkspaceError, instant, now
from .public import require_processing_allowed

COMPANY_LIMIT = 3500
MEMORY_LIMIT = 1500
MAX_CANDIDATES = 24
MEMORY_PAGE_SIZE = 96


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    """一致性散列覆盖整个源载荷，不只覆盖摘录；非摘录字段变更也使旧引用失效。"""
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _bounded(values: dict[str, str], limit: int) -> str:
    """逐字段保留带标注摘录，按实际 JSON UTF-8 字节（含转义）计量。

    每字段先限 180 字，使经营核心字段不会被超长企业名称挤掉。截断显式标注，
    不截字节、不产生坏 Unicode；整体仍超限时只舍弃末尾字段，不伪造全文。
    """
    result: dict[str, str] = {}
    for key, value in values.items():
        result[key] = value if len(value) <= 180 else value[:180] + "…[摘录]"
        if len(_json(result).encode("utf-8")) > limit:
            result.pop(key)
            break
    return _json(result)


def _terms(query: str) -> list[str]:
    """本地确定性中英文关键词；限制 SQL 表达式，不调用模型或搬运记忆全文。

    与知识库同为词/中文双字片段方案；这里只处理问题前 2000 字、最多 32 词。
    标点及 LIKE 通配符不产生检索词，不匹配时绝不补最近记忆。
    """
    words = re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_-]*", query[:2000].lower())
    tokens = list(words)
    for word in words:
        if re.fullmatch(r"[\u3400-\u9fff]+", word):
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
    return list(dict.fromkeys(tokens))[:32]


_MEETING_FIELDS = ("source_version", "execution_version", "source_digest", "authorization")
# 容量与历史总数无关，也容得下最大一次按 ID 回读。超过容量只导致重新验源，
# 不改变候选范围、排名顺序或授权。None 表示门面已拒绝该会议，并非查询失败。
MEETING_CACHE_LIMIT = 256
_MeetingStamps = OrderedDict[str, tuple[Any, ...] | None]


@dataclass(frozen=True, slots=True, repr=False)
class _MemoryProjection:
    """只在已按企业、本人、状态和来源过滤的游标中使用，不可写回。

    保留完整 data，确保变更非展示字段也能使指纹失效。排序时间和企业
    条件仍在原 SQL 中，既不把正文挂入身份映射，也不在日志输出内容。
    """

    id: str
    owner_id: str
    version: int
    data: dict[str, Any]


@dataclass(frozen=True, repr=False)
class _MemoryCandidate:
    """一次读取的候选及其证据，不挂到 ORM、Session 或长寿命门面上。

    消息只绑定本条引用的联查结果，缺行明确表示拒绝，不能再按 ID 回查。
    同次扫描共享有界会议核验字段，按需走会议门面，关键词取满时不检查尾部会议。
    每次回读都会创建新批次，即使同一事务中暂停扫描后再次验源也互不借用。
    """

    row: m.Memory | _MemoryProjection
    pair: tuple[m.Message, m.Conversation] | None
    meetings: _MeetingStamps

    @property
    def id(self) -> str:
        return self.row.id


class _ContextRepository:
    """本门面私有查询适配器；SQL 先做企业/本人/状态/来源约束再有界排名。"""

    def __init__(self, session: Session, actor: Principal, *, shared_company: bool = False):
        self.session, self.actor = session, actor
        self.shared_company = shared_company
        self.guarded_transaction: SessionTransaction | None = None
        self._read_generation = 0

    def transaction(self) -> SessionTransaction | None:
        # 在保存点内取得的锁可能随保存点回滚而释放，不能只比较最外层事务。
        return self.session.get_nested_transaction() or self.session.get_transaction()

    def require_guard(self, expected: SessionTransaction | None = None) -> SessionTransaction:
        """只允许在取得本人锁和企业锁前缀的原事务中消费来源，绝不隐式开新事务。"""
        transaction = self.transaction()
        if (
            transaction is None
            or transaction is not self.guarded_transaction
            or not transaction.is_active
            or (expected is not None and transaction is not expected)
        ):
            raise WorkspaceError(409, "memory_scope_expired", "记忆读取事务已结束，请重新获取授权")
        return transaction

    def company_lock(self) -> bool:
        # 只锁发布流程已经创建的共享 scope。member 不具有创建共享 scope 的权限，
        # 不复用会 INSERT 的 Repository.lock；不存在意味着无可用的已发布资料。
        return infrastructure.lock_existing_company(
            self.session, self.actor.tenant_id, shared=self.shared_company
        )

    def company(self, source_id: str | None = None) -> m.CompanyProfile | None:
        stmt = select(m.CompanyProfile).where(
            m.CompanyProfile.tenant_id == self.actor.tenant_id,
            m.CompanyProfile.owner_id == "",
            m.CompanyProfile.status == "active",
        )
        if source_id is not None:
            stmt = stmt.where(m.CompanyProfile.id == source_id)
        return self.session.scalar(stmt.execution_options(populate_existing=True))

    def _memory_scope(self) -> Select[tuple[m.Memory]]:
        """扫描、旧快照取样和按引用重读共用权属、状态及来源种类白名单。"""
        return select(m.Memory).where(
            m.Memory.tenant_id == self.actor.tenant_id,
            m.Memory.owner_id == self.actor.user_id,
            m.Memory.status == "active",
            m.Memory.data["source"]["kind"].as_string().in_(("manual", "message", "meeting")),
        )

    def memory_batch(self, identifiers: Sequence[str]) -> list[_MemoryCandidate]:
        """发送前复查或清理时，按本页 ID 取回原件；空批不查询，也不放宽权属。"""
        self.require_guard()
        self._read_generation += 1
        if not identifiers:
            return []
        if len(identifiers) > 256:
            raise ValueError("memory batch exceeds 256")
        stmt = self._memory_scope().where(m.Memory.id.in_(identifiers))
        # 大库逐页回读通常没有已装入的原件。复用扫描时的只读投影，减少本人锁内
        # ORM 实例和摘录的重复装配。当前事务若持有任一原件，仍刷新整批旧对象；
        # 不复用上次扫描的正文、会议判定或授权，查询条件和自动刷写均保持不变。
        if not any(
            self.session.identity_key(m.Memory, key) in self.session.identity_map for key in identifiers
        ):
            projection = stmt.with_only_columns(
                m.Memory.id, m.Memory.owner_id, m.Memory.version, m.Memory.data
            )
            return self.candidates([_MemoryProjection(*row) for row in self.session.execute(projection)])
        return self.candidates(self.session.scalars(stmt.execution_options(populate_existing=True)).all())

    def _ordered_memories(self, terms: list[str]) -> Select[tuple[m.Memory]]:
        """先在全作用域按原权重排名，词项只参与匹配和打分，不影响授权。"""
        stmt = self._memory_scope()
        if terms:
            score: Any = 0
            matches: list[Any] = []
            for term in terms:
                key = func.lower(m.Memory.data["key"].as_string()).contains(term, autoescape=True)
                value = func.lower(m.Memory.data["value"].as_string()).contains(term, autoescape=True)
                matches.extend((key, value))
                score = score + case((key, 3), else_=0) + case((value, 1), else_=0)
            stmt = stmt.where(or_(*matches)).order_by(score.desc())
        return stmt.order_by(m.Memory.updated_at.desc(), m.Memory.id.asc())

    def memory_pages(self, terms: list[str], *, compact: bool = False) -> Iterator[list[_MemoryCandidate]]:
        """在调用方已加守卫的事务内流式读取本人候选，空词表示遍历全部来源。

        非空词先按命中总分降序，再与空词路径一样按更新时间降序、ID 升序。
        单次有序查询分批构造 ORM 对象，不随页数重复扫描或跳过前面的记录。
        每页仍是未验源候选，调用者须逐项用 _memory 核对有效期和来源后再计数。
        耗尽、关闭或读取失败均释放游标，事务和锁由调用方管理，异常向上传播。
        """
        transaction = self.require_guard()
        meetings: _MeetingStamps = OrderedDict()

        stmt = self._ordered_memories(terms).execution_options(
            populate_existing=True, yield_per=MEMORY_PAGE_SIZE
        )
        try:
            if compact:
                # 仅裁去验源与装配不需要的列；使用原 WHERE、ORDER BY 和事务。
                # 同一 Session 的待写变更仍由 ORM 自动刷新，恢复游标仍核对守卫。
                projection = stmt.with_only_columns(
                    m.Memory.id, m.Memory.owner_id, m.Memory.version, m.Memory.data
                )
                with self.session.execute(projection) as projected:
                    for group in projected.partitions(MEMORY_PAGE_SIZE):
                        yield self.candidates([_MemoryProjection(*row) for row in group], meetings)
                        self.require_guard(transaction)
                return
            with self.session.scalars(stmt) as rows:
                for page in rows.partitions(MEMORY_PAGE_SIZE):
                    yield self.candidates(page, meetings)
                    # 即使用同一个 Session 在新事务再次取锁，也不能续读旧游标。
                    self.require_guard(transaction)
        finally:
            meetings.clear()

    @contextmanager
    def suspend_scan(self, batch: Sequence[_MemoryCandidate]) -> Iterator[None]:
        """语义页交给调用方后，防止同一事务的页间写入绕过下一页的会议验源。

        本人锁阻止其他事务并发改源，但不能阻止调用方自己删源或撤回。只在
        交出投影期间监听当前连接，覆盖 ORM 刷新和直接 UPDATE，不拦截执行，
        不记录 SQL 和参数。门面自身取锁的占位写入发生在组页期间，不受影响。
        """
        meetings = batch[0].meetings
        if not meetings:
            yield
            return

        def invalidate_on_write(
            _connection: Any, _cursor: Any, _sql: str, _parameters: Any, context: Any, _many: bool
        ) -> None:
            # exec_driver_sql 跳过 after_execute，须在游标执行后检查。仅明确编译为
            # SELECT 的读取（例如取当前页向量）可继续复用。驱动直写、文本 SQL
            # 和无法识别的语句都清空，避免解析 SQL 字符串误把写入当成只读。
            statement = getattr(getattr(context, "compiled", None), "statement", None)
            if getattr(statement, "is_select", False) is not True:
                meetings.clear()

        generation = self._read_generation
        connection = self.session.connection()
        event.listen(connection, "after_cursor_execute", invalidate_on_write)
        try:
            yield
        finally:
            event.remove(connection, "after_cursor_execute", invalidate_on_write)
            # 暂停时发生独立回读或有尚未刷出的变更，恢复后也必须重新核验。
            if (
                generation != self._read_generation
                or self.session.dirty
                or self.session.new
                or self.session.deleted
            ):
                meetings.clear()

    def memories(
        self,
        terms: list[str],
        source_id: str | Sequence[str] | None = None,
        *,
        candidate_window: bool = False,
    ) -> list[_MemoryCandidate]:
        """保留事务外排名的原始 24 条窗口及按 ID 重验入口，空词默认不取样。"""
        if source_id is not None:
            return self.memory_batch([source_id] if isinstance(source_id, str) else source_id)
        elif terms or candidate_window:
            stmt = self._ordered_memories(terms)
        else:
            return []
        return self.candidates(
            self.session.scalars(stmt.limit(MAX_CANDIDATES).execution_options(populate_existing=True)).all()
        )

    def candidates(
        self, rows: Sequence[m.Memory | _MemoryProjection], meetings: _MeetingStamps | None = None
    ) -> list[_MemoryCandidate]:
        """保留记忆原顺序，每页只联查一次去重后的消息及会话，纯手工页不发 SQL。

        上游已经按本人和企业限定记忆，但 JSON 中的来源 ID 不可信，联查两端
        各自重验双权属及 active 状态。候选溯源和最终指纹必须使用同一份原件。
        """
        ids = []
        for row in rows:
            source = row.data.get("source")
            identifier = (
                source.get("id") if isinstance(source, dict) and source.get("kind") == "message" else None
            )
            ids.append(identifier if isinstance(identifier, str) else None)
        unique = {identifier for identifier in ids if identifier is not None}
        pairs = self._message_pairs(unique) if unique else {}
        # 回读和独立取样必须从空集合开始，传入的空扫描缓存也必须保持原对象。
        if meetings is None:
            meetings = OrderedDict()
        return [
            _MemoryCandidate(row, pairs.get(identifier) if identifier is not None else None, meetings)
            for row, identifier in zip(rows, ids, strict=True)
        ]

    def _message_pairs(self, identifiers: set[str]) -> dict[str, tuple[m.Message, m.Conversation]]:
        # 与原候选校验一致，先写出当前事务已有变更，再强制刷新可能陈旧的
        # 身份映射。不开新事务、不提交，读取或刷新失败由调用者统一回滚。
        self.session.flush()
        pairs = self.session.execute(
            select(m.Message, m.Conversation)
            .join(m.Conversation, m.Conversation.id == m.Message.conversation_id)
            .where(
                m.Message.id.in_(identifiers),
                m.Message.tenant_id == self.actor.tenant_id,
                m.Message.owner_id == self.actor.user_id,
                m.Message.status == "active",
                m.Conversation.tenant_id == self.actor.tenant_id,
                m.Conversation.owner_id == self.actor.user_id,
                m.Conversation.status == "active",
            )
            .execution_options(populate_existing=True)
        )
        return {message.id: (message, conversation) for message, conversation in pairs}


class DecisionContextAccess:
    """供决策调用的唯一档案/记忆读取契约；返回普通映射而不是 ORM。

    固定取本人锁，再锁已存在企业 scope，与发布/撤回/记忆编辑保持相同锁顺序。
    锁持续到调用者结束当前事务；不得在锁内做任何外部请求。
    """

    def __init__(self, session: Session, actor: Principal, *, shared_company: bool = False):
        self.session, self.actor = session, actor
        # 锁模式属于整条调用链。retrieve、validate_refs 内重复 guard 也必须保持
        # 同一模式；可混合业务写入的普通调用方仍走原排他路径。
        self.repository = _ContextRepository(session, actor, shared_company=shared_company)
        self._company_ready = False

    def guard(self) -> str:
        """统一锁前缀：本人同意/所有者 → 已有企业共享 scope。

        即使这次只选记忆或知识库，也必须先获取这个前缀，避免同一事务遍历
        多种任务时先取 knowledge_scope 再取公司锁，与其他请求形成锁反序。
        主集成应在准备或核对任何资料前调用；重复锁同一行无副作用。不创建
        公司 scope，不提交；数据库异常不转换为缺少资料。
        """
        self.repository.guarded_transaction = None
        # 写守卫在本人锁内强制刷新同意记录。直接使用该次读取的代次，
        # 无须在取得企业锁前后分别再次查同一行。
        stamp = require_processing_allowed(self.session, self.actor)
        self._company_ready = self.repository.company_lock()
        self.repository.guarded_transaction = self.repository.transaction()
        return stamp

    def _company(self, row: m.CompanyProfile) -> dict[str, Any] | None:
        steps = row.data.get("steps", {})
        if not isinstance(steps, dict):
            return None
        values: dict[str, str] = {}
        for step, fields in COMPANY_STEPS.items():
            data = steps.get(step, {})
            if not isinstance(data, dict):
                continue
            for key in fields:
                value = data.get(key)
                if key != "position" and isinstance(value, str) and value.strip():
                    values[f"steps.{step}.{key}"] = value.strip()
        if not values:
            return None
        return self._view(
            row, "company_profile", "企业已发布档案", "company:published:steps", values, row.data
        )

    def _meeting_stamp(self, identifier: str) -> tuple[Any, ...] | None:
        """仅保留核验字段，转写正文不进入扫描缓存、索引或引用。

        与 MemoryAccess.validate_memory 一样，经会议门面重验身份、执行成果、
        原音及同意代次。业务拒绝或缺字段按失效处理，数据库异常仍向上传播。
        """
        from .meeting_memory import MeetingMemoryAccess
        from app.modules.task_execution.public import ExecutionError

        try:
            snapshot = MeetingMemoryAccess(self.session, self.actor).snapshot(identifier, for_recall=True)
            return tuple(snapshot[key] for key in _MEETING_FIELDS)
        except (WorkspaceError, ExecutionError, KeyError, TypeError):
            return None

    def _origin(self, candidate: _MemoryCandidate) -> dict[str, Any] | None:
        """按每条记忆自己的确认标记和溯源核验，返回旧版指纹所需的完整材料。

        同源记忆可分别绑定不同版本，不能缓存第一条的通过与否。已确认事实不
        重新要求开启自动提取。普通消息来源只要求联查成功，候选消息还必须是
        原始 user 消息，并按提取时的序列化规则校验全文，不能拿摘录摘要替代。
        """
        data = candidate.row.data
        source = data.get("source")
        provenance = data.get("candidate_provenance")
        if not isinstance(source, dict) or source.get("confirmed") is False or data.get("confirmed") is False:
            return None
        identifier = source.get("id")
        kind = source.get("kind")
        if kind == "manual":
            return source if identifier is None and not provenance else None
        if not isinstance(identifier, str):
            return None
        if kind == "meeting":
            if not isinstance(provenance, dict) or provenance.get("source_kind") != "meeting":
                return None
            meetings = candidate.meetings
            if identifier in meetings:
                meetings.move_to_end(identifier)
                stamp = meetings[identifier]
            else:
                # 门面抛出数据库异常时不写缓存。只复用实际核验字段或业务拒绝，
                # 从不将某条记忆与快照的比对结果当作同源其他记忆的授权。
                stamp = self._meeting_stamp(identifier)
                if len(meetings) >= MEETING_CACHE_LIMIT:
                    meetings.popitem(last=False)
                meetings[identifier] = stamp
            return source if stamp == tuple(provenance.get(key) for key in _MEETING_FIELDS) else None
        if kind != "message" or candidate.pair is None:
            return None
        message, conversation = candidate.pair
        if provenance:
            from .memory_access import source_digest

            if (
                not isinstance(provenance, dict)
                or provenance.get("source_kind") == "meeting"
                or message.data.get("role") != "user"
                or message.version != provenance.get("source_version")
                or source_digest(
                    {
                        "conversation_id": message.conversation_id,
                        "version": message.version,
                        "data": message.data,
                    }
                )
                != provenance.get("source_digest")
            ):
                return None
        return {
            "kind": "message",
            "message": [message.id, message.version, message.data],
            "conversation": [conversation.id, conversation.version, conversation.data],
        }

    def _memory(self, candidate: _MemoryCandidate | m.Memory) -> dict[str, Any] | None:
        # 单条 ORM 调用同样走本批验源，不能沿用上次扫描留下的判定。
        if isinstance(candidate, m.Memory):
            candidate = self.repository.candidates([candidate])[0]
        row = candidate.row
        origin = self._origin(candidate)
        if origin is None:
            return None
        expiry = row.data.get("valid_until")
        # 普通手工记忆可以没有期限。复盘经验只有在二次确认且带有效期时才写入，
        # 缺失任一标记都不能降级成永久手工记忆。反查编号本身不赋予原复盘读取权。
        if "review_id" in row.data and (row.data.get("confirmed") is not True or expiry is None):
            return None
        if expiry is not None:
            if not isinstance(expiry, str):
                return None
            try:
                if instant(expiry) <= now():
                    return None
            except WorkspaceError:
                return None
        key, value = row.data.get("key"), row.data.get("value")
        if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
            return None
        if "review_id" in row.data and len(value) > 180:
            # 普通记忆取前 180 字，可能只留下长条件。仅对确认桥的双段格式分别
            # 摘录，给两段各留 80 字和截断标记。本人改为自由文本后沿用通用规则。
            # 仍以完整 row.data 算指纹，摘录外的编辑也会使旧引用失效。
            conditions, separator, lesson = value.partition("\n经验：")
            if conditions.startswith("适用条件：") and separator and separator not in lesson:
                value = separator.join(
                    part if len(part) <= 80 else part[:80] + "…[摘录]" for part in (conditions, lesson)
                )
        values = {"key": key, "value": value}
        category = row.data.get("category")
        if isinstance(category, str):
            values["category"] = category
        return self._view(row, "memory", key[:80], "memory:confirmed:key-value", values, [row.data, origin])

    def _memory_views(self, batch: Sequence[_MemoryCandidate]) -> Iterator[dict[str, Any]]:
        """按原顺序逐项验证同批证据，失效项不占排名名额，调用方可以提前停止。"""
        for candidate in batch:
            if (view := self._memory(candidate)) is not None:
                yield view

    @staticmethod
    def _view(
        row: Any, kind: str, title: str, locator: str, values: dict[str, str], material: Any
    ) -> dict[str, Any]:
        # 大库常见的短手工记录只需编码一次。单字段截断或整体超出字节
        # 限制时仍由原算法按原插入顺序取舍，避免改变展示文本和目录摘要。
        limit = COMPANY_LIMIT if kind == "company_profile" else MEMORY_LIMIT
        encoded = None
        if isinstance(row, _MemoryProjection) and all(len(value) <= 180 for value in values.values()):
            candidate = _json(values)
            if len(candidate.encode("utf-8")) <= limit:
                encoded = candidate
        return {
            "source_id": row.id,
            "version": row.version,
            "title": title,
            "locator": locator,
            "kind": kind,
            "fingerprint": _digest(material),
            "owner_id": row.owner_id,
            "text": encoded if encoded is not None else _bounded(values, limit),
        }

    def retrieve(
        self, query: str, *, use_company_profile: bool = False, use_memories: bool = False
    ) -> list[dict[str, Any]]:
        """默认不召回；显式选择后最多一份企业档案、三条相关有效记忆。

        text 是白名单字段 JSON 摘录（3500/1500 字节上限）；不读取草稿、个人
        资料或历史版本，也不把结果持久化。未知和候选记忆从不视为已确认。
        """
        self.guard()
        results: list[dict[str, Any]] = []
        if use_company_profile and self._company_ready:
            company = self.repository.company()
            if company is not None and (view := self._company(company)) is not None:
                results.append(view)
        if use_memories:
            # 仅具体内置CPU策略可在当前守卫事务内运行。语义提供方必须由独立
            # worker走MemoryRecall三步流程，绝不因部署配置在这里隐式发网络。
            from .memory_retrieval import local_memory_strategy, MemoryRecall

            strategy = local_memory_strategy()
            if strategy is not None:
                results.extend(MemoryRecall(self.session, self.actor, strategy).retrieve_local(query))
                return results
            terms = _terms(query)
            # 空词在仓储中表示全量遍历，标点问题不能因此返回最近的私人记忆。
            if not terms:
                return results
            count = 0
            # SQL 已对全量命中排序。含时区偏移的有效期和原始来源必须逐项复核，
            # 无效项不占名额，整页失效也继续读取。拿齐三条后无需扫描低分尾部。
            for page in self.repository.memory_pages(terms):
                for view in self._memory_views(page):
                    results.append(view)
                    count += 1
                    if count == 3:
                        return results
        return results

    def validate_refs(self, refs: list[dict[str, Any]]) -> bool:
        """在当前事务重做同意、权属、来源、版本和定位核对，不吞数据库错误。

        只接收有界元数据，拒绝未知 kind/正文，防止调用方把旧摘录当新授权。
        业务撤回/注销返回 False；无引用仍检查当前处理权，不能绕过撤回。
        """
        if not isinstance(refs, list) or len(refs) > 4:
            return False
        try:
            self.guard()
        except WorkspaceError:
            return False
        if any(not isinstance(ref, dict) for ref in refs):
            return False
        for ref in refs:
            if (
                "text" in ref
                or "content" in ref
                or ref.get("kind") not in ("company_profile", "memory")
                or type(ref.get("version")) is not int
                or not all(
                    isinstance(ref.get(key), str)
                    for key in ("source_id", "owner_id", "locator", "fingerprint")
                )
            ):
                return False
        # 校验完形状再组批。缺行不补旧值，同一 ID 的多份引用也要分别比对元数据。
        identifiers = [ref["source_id"] for ref in refs if ref["kind"] == "memory"]
        memories = {item.id: item for item in self.repository.memories([], identifiers)}
        for ref in refs:
            current = None
            if ref["kind"] == "company_profile":
                row = self.repository.company(ref["source_id"]) if self._company_ready else None
                if row is not None:
                    current = self._company(row)
            else:
                memory = memories.get(ref["source_id"])
                if memory is not None:
                    current = self._memory(memory)
            if current is None or any(
                current[key] != ref[key]
                for key in ("source_id", "owner_id", "kind", "version", "locator", "fingerprint")
            ):
                return False
            if "title" in ref and current["title"] != ref["title"]:
                return False
        return True
