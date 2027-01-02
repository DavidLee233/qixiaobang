"""固定双权属的持久适配器；不提交事务、不读取其它模块私表。"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
import json
from typing import Any, cast
from pydantic_core import ValidationError, from_json
from sqlalchemy import (
    ColumnElement,
    LargeBinary,
    Select,
    Text,
    case,
    delete,
    event,
    func,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.postgresql.psycopg import PGDialect_psycopg
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from app.core import Principal
from .batching import HOT_WINDOW_ROWS
from .models import MemoryVector, SemanticRun
from .packing import MAX_DIMENSIONS, MAX_PACKED, SPLIT_HEADER, SPLIT_MIN, unpack_vector
from .validation import FINITE_ROW

# 供同库基准冻结 JSON 路径；不是业务授权、外部路由或新的环境开关。
PACKED_READ = True
BINARY_READ = True
STORED_DIGEST = True
_WIRE_TOKEN = object()


@event.listens_for(PGDialect_psycopg, "do_execute")
def _binary_result(cursor: Any, statement: str, params: Any, context: Any) -> bool | None:
    """只接管带有本模块私有标记的单页查询，避免 bytea 被文本协议展开为十六进制。

    不改变连接或池的默认游标。SQL 与绑定参数均由原 Session 编译，继续使用原事务、
    本人锁和行级策略；执行成功后返回 True，避免框架再次执行。失败让原事务回滚，
    不能在已失败的连接上自行重试；其他语句完全交给驱动默认处理。
    """
    if context is None or context.execution_options.get("qxb_vector_wire") is not _WIRE_TOKEN:
        return None
    cursor.execute(statement, params, binary=True)
    return True


def decode_maintenance(raw: str) -> list[float]:
    """只接收 PG JSON 原文。不能用副本自带的摘要或校验和证明原文合法。

    快速解码器可能拒绝历史 JSON 中的大整数等表示。异常时退回原驱动同款
    解析及原有数值校验，避免因解析器差异误删。非数组返回空行，永远不满足
    高维模型。数据库或后备解析器异常交给调用方回滚，不能把异常当作删除许可。
    """
    try:
        return cast(list[float], FINITE_ROW.validate_json(raw))
    except ValidationError:
        values = json.loads(raw)
        return values if FINITE_ROW.isinstance_python(values) else []


def _current_digest() -> Any:
    """两种投影共享同一内容绑定。仅 PG 使用；基准可切回逐次计算的旧路径。

    新行由数据库触发器覆盖摘要。旧行未维护时为空，COALESCE 才需要读出
    可能位于表外的大 JSON；不依赖副本头、物理行号、客户端值或历史事务。
    """
    original = func.sha256(func.convert_to(MemoryVector.vector.cast(Text), "UTF8"), type_=LargeBinary)
    if not STORED_DIGEST:
        return original
    return func.coalesce(MemoryVector.vector_digest, original, type_=LargeBinary)


def is_packed(raw: str | bytes) -> bool:
    """二进制与文本投影使用相同的非 JSON 前缀，不能按内容是否可打印猜测类型。"""
    return raw.startswith(b"!") if isinstance(raw, bytes) else raw.startswith("!")


def _repeated_floats(raw: bytes) -> list[float] | None:
    """为单行旧 JSON 复用重复的浮点片段。未命中或格式异常时由调用方整行解析。

    只处理有界的二进制原文，先探测相邻片段，避免给一般稠密行建立字典。
    探测仅决定是否尝试，实际复用要求原文字节完全相同。每段都必须独立
    解出非空的纯浮点列表，故切下的逗号只能是顶层元素分隔符。整数、布尔、
    嵌套结构等交回原解析器，不能通过拼接或强转改变坐标类型及校验语义。

    片段只活到本行返回，复用的 float 不可变。每行仍返回独立列表，不产生
    副本摘要或认证标记，不保留来源信息。有限性、维度和来源由原流程重验。
    """
    if raw[:1] != b"[" or raw[-1:] != b"]":
        return None
    # 先比整块，几项连续零值不足以说明该行适合分段。起点与后续切分
    # 一致，保证通过探测就有可直接复用的完整片段。
    first = raw.find(b",", 513, 577)
    if first < 0:
        return None
    stop = raw.find(b",", first + 513, first + 577)
    if stop < 0 or not raw.startswith(raw[first : stop + 1], stop):
        return None

    blocks: dict[bytes, list[float]] = {}
    result: list[float] = []
    start, end = 1, len(raw) - 1
    while start < end:
        # 约半 KiB 一段，兼顾局部改值时的重解成本和短数字的循环次数。
        stop = raw.find(b",", start + 512)
        if stop < 0:
            stop = end
        part = raw[start:stop]
        values = blocks.get(part)
        if values is None:
            try:
                values = from_json(b"[" + part + b"]", cache_strings=False, allow_partial=False)
            except ValueError:
                return None
            if not values or set(map(type, values)) != {float}:
                return None
            blocks[part] = values
        result.extend(values)
        start = stop + 1
    # 最后一个逗号若恰好落在切分处，不能把缺失的末元素当作正常结束。
    return result if start == len(raw) else None


def decode_payload(raw: str | bytes) -> tuple[list[float] | array[float], bytes | None] | None:
    """仅 SQL 投影可加感叹号前缀。合法 JSON 不会以此开头，坏副本必须回读。"""
    if is_packed(raw):
        return unpack_vector(raw[1:])
    # 仅 PG 二进制投影的较长 JSON 值值得探测。上限按每维 32 字节给常规
    # 双精度表示留余量，超长原文仍完整读取，不扩大单行片段字典。
    if isinstance(raw, bytes) and 4096 <= len(raw) <= MAX_DIMENSIONS * 32:
        repeated = _repeated_floats(raw)
        if repeated is not None:
            return repeated, None
    try:
        values = from_json(raw, cache_strings=False, allow_partial=False)
    except ValueError:
        return None
    return (values, None) if isinstance(values, list) else None


def check_original(raw: str) -> list[float] | None:
    """仅给选缺首验使用。一次解析验证全数组，拒绝布尔、字符串和非有限数。

    不接受排名副本。严格解析器拒绝时由调用方按旧路径重读原始类型再判定，
    兼容历史整数表示；此处不捕获数据库等运行异常，也不登记合法性标记。
    """
    try:
        return cast(list[float], FINITE_ROW.validate_json(raw))
    except ValidationError:
        return None


@dataclass(frozen=True, slots=True)
class VectorRead:
    """只读投影，不持有 ORM 状态。来源和坐标均不进入调试输出。"""

    source_id: str = field(repr=False)
    source_version: int
    fingerprint: str = field(repr=False)
    space: str
    vector: list[float] | array[float] = field(repr=False)
    content_digest: bytes | None = field(default=None, repr=False)
    split: bool = field(default=False, repr=False)


class CheckedOriginal(VectorRead):
    """本次原文已验数值。仅供选缺复核来源和维数，转换结果不参与排名或写回。"""

    __slots__ = ()


@dataclass(frozen=True, slots=True, repr=False)
class VectorProof:
    """本次 SQL 可见行的元数据和原文摘要。摘要本身不能证明数值合法或来源已授权。"""

    source_id: str
    source_version: int
    fingerprint: str
    content_digest: bytes


@dataclass(frozen=True, slots=True, repr=False)
class MaintenanceEntry(VectorProof):
    """本人维护页的短投影。保留异空间行供回收，不加载 JSON、二进制副本或正文。"""

    space: str
    absent: bool
    legacy: bool
    resident: bool


@dataclass(frozen=True)
class MaintenanceWindow:
    """一次后台事务允许处理的主键区间 (after, through]，仅在本人锁内确定。"""

    after: str | None
    through: str


class Store:
    def __init__(self, session: Session, actor: Principal):
        self.s, self.actor = session, actor
        # 仅限制本次清理扫描；绝不能限制撤权后的全量删除或正常召回。
        self.window: MaintenanceWindow | None = None
        # 只用于当前持锁事务：窗口预取短投影，绝不跨事务复用或缓存授权。
        self._preview: tuple[int, Callable[[MaintenanceEntry], bool]] | None = None
        self._entries: list[MaintenanceEntry] | None = None

    def runs(self) -> Select[tuple[SemanticRun]]:
        return select(SemanticRun).where(
            SemanticRun.tenant_id == self.actor.tenant_id, SemanticRun.owner_id == self.actor.user_id
        )

    def parent(self, parent_id: str) -> SemanticRun | None:
        return self.s.scalar(
            self.runs().where(SemanticRun.parent_id == parent_id).execution_options(populate_existing=True)
        )

    def get(self, identifier: str) -> SemanticRun | None:
        return self.s.scalar(
            self.runs().where(SemanticRun.id == identifier).execution_options(populate_existing=True)
        )

    def _scope(self) -> Select[tuple[MemoryVector]]:
        return (
            select(MemoryVector)
            .where(
                MemoryVector.tenant_id == self.actor.tenant_id,
                MemoryVector.owner_id == self.actor.user_id,
            )
            .execution_options(populate_existing=True)
        )

    def vectors(self, identifiers: Sequence[str] | None = None) -> list[MemoryVector]:
        """补建写回需要可修改的 ORM 对象；无参仅用于既有小样本检查。"""
        query = self._scope()
        if identifiers is not None:
            if not identifiers:
                return []
            if len(identifiers) > 256:
                raise ValueError("memory batch exceeds 256")
            query = query.where(MemoryVector.source_id.in_(identifiers))
        return list(self.s.scalars(query))

    def vector_proofs(self, identifiers: Sequence[str], space: str) -> list[VectorProof] | None:
        """高维选缺使用短投影。None 表示方言不支持，空列表表示本页无匹配项。

        复用双权属和 RLS，强制限定当页来源与模型空间。PostgreSQL 内置函数
        写入时对完整 JSON 文本的 UTF-8 字节取摘要；旧行按需计算。
        命中仅证明同一份原文曾经通过校验，查询失败必须向上抛出。
        """
        if not identifiers:
            return []
        if len(identifiers) > 256:
            raise ValueError("memory batch exceeds 256")
        if self.s.get_bind().dialect.name != "postgresql":
            return None
        query = (
            self._scope()
            .with_only_columns(
                MemoryVector.source_id,
                MemoryVector.source_version,
                MemoryVector.fingerprint,
                _current_digest().label("validation_digest"),
            )
            .where(MemoryVector.space == space, MemoryVector.source_id.in_(identifiers))
        )
        with self.s.execute(query) as rows:
            return [VectorProof(key, version, fp, bytes(value)) for key, version, fp, value in rows]

    def rank_prefixes(
        self, identifiers: Sequence[str], space: str, dimensions: int
    ) -> list[tuple[str, bytes | None]]:
        """本人锁内仅取当前页的高位。不得将这里的结果用作授权、正式分数或合法性标记。

        按实际长度筛出新格式，避免对旧副本、损坏或超长列做整列传输。
        一次子串切片取齐头和高位，原文摘要来自同一条 SQL，不为比较头重复解压。
        不支持的驱动、缺失行、摘要失配都不能排除候选；调用方仍按原范围精读。
        """
        if not identifiers:
            return []
        if len(identifiers) > 256 or not SPLIT_MIN <= dimensions <= MAX_DIMENSIONS:
            raise ValueError("invalid memory prefix page")
        dialect = self.s.get_bind().dialect
        if not (
            PACKED_READ and BINARY_READ and isinstance(dialect, PGDialect_psycopg) and not dialect.is_async
        ):
            return []
        packed = MemoryVector.packed
        prefix = case(
            (
                func.octet_length(packed) == SPLIT_HEADER + 8 * dimensions,
                func.substr(packed, 1, SPLIT_HEADER + 3 * dimensions, type_=LargeBinary),
            ),
        )
        query = (
            self._scope()
            .with_only_columns(MemoryVector.source_id, _current_digest(), prefix)
            .where(MemoryVector.space == space, MemoryVector.source_id.in_(identifiers))
            .execution_options(qxb_vector_wire=_WIRE_TOKEN)
        )
        with self.s.execute(query) as rows:
            return [(key, raw if raw and raw[:32] == token else None) for key, token, raw in rows]

    def scan_vectors(
        self, identifiers: Sequence[str], space: str, *, certify: bool = False
    ) -> Iterator[VectorRead]:
        """选缺、排名分别在各自事务内重读一页，绝不把派生向量跨事务缓存。

        复用双权属过滤，在库内排除异空间行。仅在此投影把 JSON 取作文本，
        避免驱动提前为整页分配浮点列表。按行严格解码，不作字符串、布尔到
        数值的类型强转；版本、指纹、维数与坐标合法性仍由索引层独立判断。
        坏缓存不参加排名，由下一次获授权的选缺流程补建。数据库错误照常
        上抛，不在这里提交、重试或删除任何记录。
        """
        if not identifiers:
            return
        if len(identifiers) > 256:
            raise ValueError("memory batch exceeds 256")
        # 只有确实读取原文才能给原文登记合法性标记。副本头和校验和可用于
        # 排名加速，但不是原文数值合法的证明；否则选缺会让维护漏掉坏原文。
        # 已命中的行不进入选缺回读，日常排名仍可走原有无损副本路径。
        yield from self._read_page(identifiers, space, certify, PACKED_READ and not certify)

    def _read_page(
        self, identifiers: Sequence[str], space: str, certify: bool, packed: bool
    ) -> Iterator[VectorRead]:
        """同一条语句内校验原文摘要并只投影一种表示，避免跨事务复用向量。

        无副本和旧程序单独更新 JSON 时走原文。副本校验失败按页收集 ID，
        关闭原游标后仅重读一次原文。重读仍限定双权属与空间，不吞数据库异常。
        """
        raw_text = MemoryVector.vector.cast(Text)
        payload: Any = raw_text
        native = False
        if packed and self.s.get_bind().dialect.name == "postgresql":
            binary = MemoryVector.packed
            # 仅同步 psycopg 的整页结果走二进制协议，CASE 的两臂必须同为 bytea。
            # 无副本或长度超限时直接取原文，不能把任意大小的坏副本带出数据库。
            dialect = self.s.get_bind().dialect
            native = BINARY_READ and isinstance(dialect, PGDialect_psycopg) and not dialect.is_async
            encoded: ColumnElement[Any]
            if native:
                original = func.convert_to(raw_text, "UTF8", type_=LargeBinary)
                encoded = literal(b"!", type_=LargeBinary).op("||")(binary)
            else:
                original = raw_text
                encoded = literal("!", type_=Text) + func.encode(binary, "base64", type_=Text)
            payload = case(
                (binary.is_(None), original),
                (
                    (func.octet_length(binary) <= MAX_PACKED)
                    & (func.substr(binary, 1, 32) == _current_digest()),
                    encoded,
                ),
                else_=original,
            )
        query = (
            self._scope()
            .with_only_columns(
                MemoryVector.source_id,
                MemoryVector.source_version,
                MemoryVector.fingerprint,
                payload,
            )
            .where(MemoryVector.space == space, MemoryVector.source_id.in_(identifiers))
        )
        if native:
            query = query.execution_options(qxb_vector_wire=_WIRE_TOKEN)
        retry: list[str] = []
        with self.s.execute(query) as rows:
            for identifier, version, fingerprint, raw in rows:
                if raw is None:
                    continue
                if certify:
                    # 认证只绑定第二次读取的实际原文，不能沿用首查摘要。异常格式
                    # 回退时也仅允许 JSON，避免把二进制投影误当成原文签发标记。
                    if raw.startswith("!"):
                        continue
                    checked = check_original(raw)
                    if checked is not None:
                        original_digest = sha256(raw.encode("utf-8")).digest()
                        yield CheckedOriginal(
                            identifier, version, fingerprint, space, checked, original_digest
                        )
                        continue
                decoded = decode_payload(raw)
                if decoded is None:
                    if packed and is_packed(raw):
                        retry.append(identifier)
                    continue
                values, token = decoded
                if certify and token is None:
                    token = sha256(raw.encode("utf-8")).digest()
                # 只有已成功解码的原生分平面副本才提示后续页尝试短读。旧库或
                # 可压缩模板仍用一次查询，不因存在高维模型而增加每页往返。
                split = token is not None and isinstance(raw, bytes) and raw[65:66] == b"S"
                yield VectorRead(identifier, version, fingerprint, space, values, token, split)
        if retry:
            yield from self._read_page(retry, space, certify, False)

    @property
    def supports_proofs(self) -> bool:
        return self.s.get_bind().dialect.name == "postgresql"

    def maintenance_bounds(self) -> tuple[int, str | None]:
        """首批只取本人数量与键上界，防止持续插入把一轮维护无限延长。"""
        count, last = self.s.execute(
            self._scope().with_only_columns(
                func.count(MemoryVector.source_id), func.max(MemoryVector.source_id)
            )
        ).one()
        return count, last

    def prepare_window(self, base: int, verified: Callable[[MaintenanceEntry], bool]) -> None:
        """高维批次同时取边界和短投影。验证函数只判定能否扩窗，不决定是否可用。"""
        self._preview = base, verified

    def restrict_maintenance(self, after: str | None, last: str, limit: int) -> int:
        """预读本批有限个主键或元数据，不带出正文。锁内选界，删掉末行也能以原键续扫。

        所有比较都由数据库按主键排序规则执行。无结果时不调用 prune，以免把
        空区间误当作未分批。单个 Store 仅属于当前事务，不在下一批复用。
        """
        key = MemoryVector.source_id
        query = self._scope().with_only_columns(key).where(key <= last)
        if after is not None:
            query = query.where(key > after)
        if self._preview is not None:
            base, verified = self._preview
            self._preview = None
            if not 0 < limit <= HOT_WINDOW_ROWS:
                raise ValueError("maintenance window out of bounds")
            rows = self._metadata(query.order_by(key).limit(limit))
            if len(rows) > base and not all(map(verified, rows)):
                rows = rows[:base]
            if rows:
                self.window = MaintenanceWindow(after, rows[-1].source_id)
            self._entries = rows
            return len(rows)
        keys = list(self.s.scalars(query.order_by(key).limit(limit)))
        if keys:
            self.window = MaintenanceWindow(after, keys[-1])
        return len(keys)

    def _maintenance_scope(self) -> Select[tuple[MemoryVector]]:
        """原事务入口不设窗口；高低维共用同一组边界，后续页仍按主键前进。"""
        query = self._scope()
        if self.window is not None:
            query = query.where(MemoryVector.source_id <= self.window.through)
            if self.window.after is not None:
                query = query.where(MemoryVector.source_id > self.window.after)
        return query

    def vector_pages(self) -> Iterator[list[MemoryVector]]:
        """低维或无数据库摘要支持时，继续逐页验原文，不补写副本。"""
        cursor = None
        while True:
            query = self._maintenance_scope().order_by(MemoryVector.source_id).limit(64)
            if cursor is not None:
                query = query.where(MemoryVector.source_id > cursor)
            batch = list(self.s.scalars(query))
            if not batch:
                return
            cursor = batch[-1].source_id
            yield batch

    def _metadata(self, query: Select[Any]) -> list[MaintenanceEntry]:
        """复用当前双权属和数据库键序。只取版本、指纹、摘要等标量，保留异空间行。"""
        owner = (self.actor.tenant_id, self.actor.user_id)
        projection = query.with_only_columns(
            MemoryVector.source_id,
            MemoryVector.source_version,
            MemoryVector.fingerprint,
            _current_digest().label("validation_digest"),
            MemoryVector.space,
            MemoryVector.packed.is_(None),
            MemoryVector.vector_digest.is_(None),
        )
        return [
            MaintenanceEntry(
                key,
                version,
                fp,
                bytes(token),
                space,
                absent,
                legacy,
                self.s.identity_key(MemoryVector, (*owner, key)) in self.s.identity_map,
            )
            for key, version, fp, token, space, absent, legacy in self.s.execute(projection)
        ]

    def maintenance_pages(self) -> Iterator[list[MaintenanceEntry]]:
        """在本人锁内按主键末列前进，允许上一页被删除，不跨页保存标识。

        不能只查当前模型空间，否则切换模型后旧空间的行将无法回收。
        锁前已被本会话持有的实例可能过时，即使数值标记命中也要求重新装载。
        """
        if self._entries is not None:
            # 仅完整处理已选区间；即使回退，未纳入的键仍由下一事务重新查询。
            for start in range(0, len(self._entries), 64):
                yield self._entries[start : start + 64]
            return
        cursor = None
        while True:
            query = self._maintenance_scope().order_by(MemoryVector.source_id).limit(64)
            if cursor is not None:
                query = query.where(MemoryVector.source_id > cursor)
            batch = self._metadata(query)
            if not batch:
                return
            cursor = batch[-1].source_id
            yield batch

    def maintenance_checks(self, identifiers: Sequence[str]) -> list[tuple[VectorRead, bytes]]:
        """对已验源且无需写回的冷页执行只读复核，最多 64 行，不进入身份映射。

        与可写路径同一双权属、主键次序和摘要表达式。原文与摘要在同一语句
        获取，不沿用元数据页的摘要；即使内容变化也只登记本次亲自校验的值。
        """
        if not identifiers:
            return []
        if len(identifiers) > 64:
            raise ValueError("maintenance page exceeds 64")
        query = (
            self._scope()
            .with_only_columns(
                MemoryVector.source_id,
                MemoryVector.source_version,
                MemoryVector.fingerprint,
                MemoryVector.space,
                MemoryVector.vector.cast(Text),
                _current_digest().label("validation_digest"),
            )
            .where(MemoryVector.source_id.in_(identifiers))
            .order_by(MemoryVector.source_id)
        )
        return [
            (VectorRead(key, version, fp, space, decode_maintenance(raw)), bytes(token))
            for key, version, fp, space, raw, token in self.s.execute(query)
        ]

    def maintenance_vectors(self, identifiers: Sequence[str]) -> list[tuple[MemoryVector, bytes]]:
        """按页重读要校验或补写的本人行，摘要与坐标必须来自同一条语句。

        复用锁后的 populate_existing，覆盖等待期间变化的旧对象；按主键排序
        保持补写名额的分配顺序。空批绝不能退化为全库查询。
        """
        if not identifiers:
            return []
        if len(identifiers) > 64:
            raise ValueError("maintenance page exceeds 64")
        query = (
            self._scope()
            .add_columns(_current_digest().label("validation_digest"))
            .where(MemoryVector.source_id.in_(identifiers))
            .order_by(MemoryVector.source_id)
        )
        return [(item, bytes(token)) for item, token in self.s.execute(query)]

    def refresh_digests(self, identifiers: Sequence[str]) -> None:
        """只在本人维护锁内对仍缺摘要的有效旧行触发一次数据库计算。

        运行角色没有直接写摘要权限。原样赋值副本列使 0035 的已有副本也能
        补齐，不传输坐标、不改时间戳；和回收共用事务，空批不执行更新。
        """
        if not identifiers:
            return
        if len(identifiers) > 64:
            raise ValueError("maintenance page exceeds 64")
        self.s.execute(
            update(MemoryVector)
            .where(
                MemoryVector.tenant_id == self.actor.tenant_id,
                MemoryVector.owner_id == self.actor.user_id,
                MemoryVector.source_id.in_(identifiers),
                MemoryVector.vector_digest.is_(None),
            )
            .values(packed=MemoryVector.packed)
            .execution_options(synchronize_session=False)
        )

    def invalidate(self, source_id: str | None = None) -> int:
        statement = delete(MemoryVector).where(
            MemoryVector.tenant_id == self.actor.tenant_id, MemoryVector.owner_id == self.actor.user_id
        )
        if source_id is not None:
            statement = statement.where(MemoryVector.source_id == source_id)
        return cast(CursorResult[Any], self.s.execute(statement)).rowcount

    def invalidate_sources(self, source_ids: tuple[str, ...]) -> int:
        """删除一批本人的记忆向量；空集合绝不降级为删除整个作用域。

        ID 由拥有来源关系的模块查询，不接收 SQL 子查询或其它模块 ORM。
        单批至多256项，避免驱动参数上限；双权属谓词与数据库RLS共同约束，
        即使调用者误传其他主体ID，也不能删除其派生资料。不提交或改账务。
        """
        if not source_ids:
            return 0
        if len(source_ids) > 256:
            raise ValueError("at most 256 source identifiers per batch")
        statement = delete(MemoryVector).where(
            MemoryVector.tenant_id == self.actor.tenant_id,
            MemoryVector.owner_id == self.actor.user_id,
            MemoryVector.source_id.in_(source_ids),
        )
        return cast(CursorResult[Any], self.s.execute(statement)).rowcount
