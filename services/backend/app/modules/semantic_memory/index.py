"""本人持久语义索引：冷启动补建、流式精确排名与离线回收。

来源由工作区端口按权属、状态、有效期、原消息或会议证据逐页过滤。向量读取
最多合并两个已授权页，堆仅保存最优的少量行，不把全库正文、向量或 ID 列表装进任务。
调用方持本人锁并负责事务、同意代次及预算；本模块不发请求、不提交事务。
"""

from __future__ import annotations

from array import array
from collections.abc import Iterator
from hashlib import sha256
from heapq import heappush, heapreplace
from itertools import batched, chain, islice
import math
from typing import Any

from app.modules.knowledge.retrieval import unit_vector
from app.modules.task_execution.domain import digest, require
from app.modules.workspace.semantic_access import ConfirmedScope, query_terms
from app.providers.common import ProviderError
from .infrastructure import CheckedOriginal, MaintenanceEntry, Store, VectorRead
from .models import MemoryVector
from .packing import SPLIT_HEADER, SPLIT_MIN, pack_vector, valid_prefix
from .validation import FINITE_ROW, validated, validation_key

Row = dict[str, Any]
Heap = list[tuple[float, int, Row]]
OUTBOUND_LIMIT = 24
# 仅供隔离基准切回原 ORM 目录。两路都逐页重验来源，不能跳过授权或改变顺序。
OPTIMIZED_SCAN = True
PREFIX_READ = True  # 隔离基准可还原单次全读，业务请求不可切换。
BATCH_RANK = True  # 仅隔离基准可还原逐页短读，不从请求或部署变量取值。
_GROUP_ROWS = 192
_MIN_SPLIT_ROWS = 8
_PREFIX_MARGIN = 0.0005
_DENSE_MIN_DIMENSIONS = 768


class _Cosine:
    """一次排名共享一个单位查询，不跨排名保存坐标或分数，也不改变数据库中的缓存。

    高维浮点列表按行使用已有 NumPy 执行逐元素运算。两次求和仍使用原来的
    math.fsum 与相同的逐项乘积顺序，避免矩阵乘法改变接近零或同分的名次。
    不使用 BLAS 线程池；只在高维路径首次需要时加载数值库。
    """

    def __init__(self, query: tuple[float, ...], *, positive_only: bool = False):
        self.query = unit_vector(query)
        # 只有候选入堆允许将确定为负的分数折为零；完整打分仍保留负分。
        # 缩放后的两个因子绝对值都不超过 1。n 项乘加的绝对误差按
        # n²·eps 保守计，另留余量覆盖除以正范数、乘积再舍入及下溢。
        # 只在整个误差区间都进不了堆时放弃，绝不用近似值排位或判同分。
        self.negative_bound = -8 * math.ulp(1.0) * len(query) ** 2 if positive_only else None
        self.cutoff = 0.0
        self._last_input: bytes | None = None
        self._last_score = 0.0
        self._last_squares: bytes | None = None
        self._last_norm = 0.0
        if len(query) >= _DENSE_MIN_DIMENSIONS:
            import numpy as np

            self.dense = np.asarray(self.query, dtype=np.float64)

    def excluded(self, prefixes: list[tuple[str, bytes | None]]) -> set[str]:
        """仅剔除上界严格低于满堆下限的行；分数及同分次序仍由完整坐标决定。

        截去 40 个低位后，正规数的逐项相对误差不超过 2^-12，次正规数的
        绝对误差小于 2^-1034。最大幅值至少 2^-1000 时，向量相对二范数
        误差不超过 2^-12 + sqrt(8192)·2^-34。归一化后距离至多为其两倍，
        与单位查询的内积误差也受此界约束。0.0005 另留超过 1e-5 余量，
        覆盖两路缩放、乘法、求和与开方舍入（8·n²·eps < 1.2e-7）。
        极小幅值、非有限数、校验失败一律精读，绝不根据前缀记为已验证。
        """
        import numpy as np

        width = len(self.query)
        safe = [(key, raw) for key, raw in prefixes if raw and valid_prefix(raw, width)]
        if not safe:
            return set()
        # 一页一次分配，低字节补零；显式小端，按行规约，不使用多线程 BLAS。
        matrix = np.zeros((len(safe), width), dtype="<f8")
        planes = matrix.view(np.uint8).reshape(len(safe), width, 8)
        for i, (_, raw) in enumerate(safe):
            planes[i, :, 5:] = np.frombuffer(raw, dtype=np.uint8, offset=SPLIT_HEADER).reshape(3, width).T
        with np.errstate(under="ignore", invalid="ignore"):
            scales = np.abs(matrix).max(axis=1)
            usable = np.isfinite(scales) & (scales >= 2.0**-1000)
            matrix[~usable] = 0.0
            matrix /= np.where(usable, scales, 1.0)[:, None]
            # 直接规约，避免合并读页后再分配两个同等大小的乘积矩阵。
            # 只用于有保守余量的剔除判断，完整精算仍保留原来的逐项求和。
            lengths = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))
            dots = np.einsum("ij,j->i", matrix, self.dense)
            skip = usable & (dots < (self.cutoff - _PREFIX_MARGIN) * lengths)
        return {key for (key, _), discard in zip(safe, skip, strict=True) if discard}

    def score(self, values: list[float] | array[float]) -> float:
        # 调用方已核对维数。JSON 可能混入布尔、字符串或任意精度整数；
        # 不能允许数组转换把坏数据强制变成合法浮点。混合数值沿用标量协议。
        if len(values) < _DENSE_MIN_DIMENSIONS:
            vector = unit_vector(tuple(values))
            return math.fsum(a * b for a, b in zip(self.query, vector, strict=True))

        import numpy as np

        if not isinstance(values, array):
            # 旧库 JSON 每行可达 8192 维。由内建迭代器汇总实际类型，避免每个坐标
            # 执行一次 Python 生成器；仅纯 float 行可直接拷入连续双精度缓冲。
            # 不用 isinstance(float) 或 NumPy 隐式转换放行 bool、整数或数值字符串。
            # 仅排名阶段使用临时数组，不改仓储返回值及原文认证，不跨请求缓存。
            if set(map(type, values)) != {float}:
                vector = unit_vector(tuple(values))
                return math.fsum(a * b for a, b in zip(self.query, vector, strict=True))
            values = array("d", values)
        row = np.asarray(values, dtype=np.float64)
        # max 传播 NaN；先按最大绝对值缩放，避免有限大数平方溢出。零向量
        # 与非有限缓存均不参与排名，后者仍由选缺和定期清理负责修复。
        scale = np.abs(row).max()
        if not math.isfinite(scale) or scale == 0:
            return 0.0
        with np.errstate(under="ignore"):
            # array 的 NumPy 视图与解码结果共享内存，缩放到新数组以保留原值。
            row = row / scale
            # 先判断未除范数的内积，避免对明确反向的行构造两份 Python 列表。
            # 接近抵消、极小正数和所有可能入堆的行仍逐项按原顺序精算。
            previous = None
            if self.negative_bound is not None:
                dot = float((self.dense * row).sum())
                if dot < self.negative_bound:
                    return 0.0
                # 只在单次本人排名内复用上一条精算的双精度输入。比较完整字节，
                # 不用摘要或相似度判等；来源授权、版本核对和同分序号逐行独立。
                # 保留不可变副本，调用方即便复用可写数组也不会让旧分数串到新行。
                if isinstance(values, array) and values.typecode == "d":
                    previous = values.tobytes()
                    if previous == self._last_input:
                        return self._last_score
            squares = row * row
            if self.negative_bound is not None and self.cutoff > 0:
                # 满堆后才有精确下限。缩放后至少一维绝对值为 1，平方和在
                # [1,n]，非负累加及开方的相对误差为 O(n·eps)，点积绝对
                # 误差至多 O(n²·eps)。沿用上面的宽界；贴边时仍走两次 fsum。
                if dot / math.sqrt(float(squares.sum())) < self.cutoff + self.negative_bound:
                    return 0.0
            # 不同符号的向量可能具有相同的平方序列。只在本次排名内、通过
            # 原有预筛后比较全部双精度字节，命中仅复用同序 fsum 和开方结果。
            # 即使极小值平方下溢为零，也仍用本行原有的符号与低位重算点积。
            # 仅多留上一条精算的平方序列，不持有调用方的可变数组。
            if self.negative_bound is None:
                norm = math.sqrt(math.fsum(squares.tolist()))
            else:
                squared = squares.tobytes()
                if squared != self._last_squares:
                    self._last_norm = math.sqrt(math.fsum(squares.tolist()))
                    self._last_squares = squared
                norm = self._last_norm
            row /= norm
            score = math.fsum((self.dense * row).tolist())
            if previous is not None:
                self._last_input, self._last_score = previous, score
            return score


def _offer(heap: Heap, score: float, ordinal: int, row: Row) -> None:
    """同分按工作区稳定顺序，唯一序号避免比较正文；空间上限与库规模无关。"""
    entry = (score, -ordinal, row)
    if len(heap) < OUTBOUND_LIMIT:
        heappush(heap, entry)
    elif entry > heap[0]:
        heapreplace(heap, entry)


class Catalog:
    """增量摘要覆盖全部可见投影及顺序。每行是固定长度摘要，不拼接可变长原文。"""

    def __init__(self, scope: ConfirmedScope):
        self.scope = scope
        self._hash = sha256()
        self.count = 0

    def pages(self) -> Iterator[list[Row]]:
        for page in self.scope.pages(compact=OPTIMIZED_SCAN):
            for row in page:
                self._hash.update(digest(row).encode("ascii"))
            self.count += len(page)
            yield page

    @property
    def fingerprint(self) -> str:
        return self._hash.hexdigest()

    def replay(self, identifiers: list[str]) -> list[Row]:
        """重放只读来源，不依赖缓存寿命，不额外触发补建或重排。"""
        require(
            len(identifiers) <= 3 and len(set(identifiers)) == len(identifiers), "semantic_source_changed"
        )
        selected = {
            row["source_id"]: row for page in self.pages() for row in page if row["source_id"] in identifiers
        }
        require(len(selected) == len(identifiers), "semantic_source_changed")
        return [selected[key] for key in identifiers]


REPAIR_LIMIT = 256


def _groups(catalog: Catalog, *, combine: bool, single_first: bool) -> Iterator[tuple[int, list[Row]]]:
    """只合并本次目录已经验源的连续页，返回原始起始序号与投影，不持有向量。

    排名首批单读以尽快取得精确下限；选缺没有下限，首批也能合并。后续最多
    两个来源页、192 行；若上游将来放大页长，仍按行切开。按已发出的行数计序，
    不从可能已经前进到下一页的 catalog.count 倒推，保证过滤后稀疏页的同分顺序。
    """
    offset = 0
    pages = iter(catalog.pages())
    if not combine:
        for page in pages:
            yield offset, page
            offset += len(page)
        return
    first = islice(pages, 1 if single_first else 0)
    pairs = (list(chain.from_iterable(pair)) for pair in batched(pages, 2))
    for rows in chain(first, pairs):
        if len(rows) <= _GROUP_ROWS:
            yield offset, rows
            offset += len(rows)
            continue
        for start in range(0, len(rows), _GROUP_ROWS):
            group = rows[start : start + _GROUP_ROWS]
            yield offset, group
            offset += len(group)


class MemoryIndex:
    def __init__(self, store: Store, route: Row, *, repair_limit: int = REPAIR_LIMIT):
        self.store = store
        self.space = digest(route)
        self.dimensions = route["dimensions"]
        # 名额属于整轮而非单页，后台只把上次已提交后的余额交给新实例。
        self.repair_limit = self.repairs_left = repair_limit
        self.verified_window = False

    def _combine_reads(self) -> bool:
        """只调整高维 PG 查询粒度。低维、非 PG 和历史全读基准保留各自的读页成本。"""
        return (
            BATCH_RANK and PREFIX_READ and self.dimensions >= SPLIT_MIN and self.store.supports_proofs is True
        )

    def prepare_window(self, base: int) -> bool:
        """仅高维 PG 可合并元数据查询。任何未验证、需回写或驻留行都退回普通批量。

        检查限于是否适合扩大窗口，不持有缓存锁访问数据库。正式处理仍逐页
        重读来源及标记：并发淘汰只导致回读，不允许从预判推导权限或合法性。
        """
        if self.dimensions < _DENSE_MIN_DIMENSIONS or not self.store.supports_proofs:
            return False
        actor = self.store.actor
        partition = (actor.tenant_id, actor.user_id, self.space, self.dimensions)

        def verified(entry: MaintenanceEntry) -> bool:
            return (
                entry.space == partition[2]
                and not (entry.absent or entry.legacy or entry.resident)
                and validated.peek(validation_key(*partition, entry.source_id, entry.content_digest))
            )

        self.store.prepare_window(base, verified)
        return True

    def _current(self, item: MemoryVector | VectorRead | MaintenanceEntry, source: Row | None) -> bool:
        """来源必须来自本次已授权页，缓存本身不授予读取权。"""
        return (
            source is not None
            and item.space == self.space
            and item.source_version == source["version"]
            and item.fingerprint == source["fingerprint"]
        )

    def _matches(self, item: MemoryVector | VectorRead, source: Row | None) -> bool:
        return (
            self._current(item, source)
            and isinstance(item.vector, (list, array))
            and len(item.vector) == self.dimensions
        )

    def _valid(self, item: MemoryVector | VectorRead, source: Row | None) -> bool:
        """选缺和清理只需判断可用性，不对整页高维向量再做一遍缩放与归一化。

        与排名的 unit_vector 保持同一数值边界：拒绝布尔、非有限值及转浮点
        溢出的整数。全零向量合法但不会命中，不能把它当作损坏项反复收费。
        """
        # 仓储只从已通过有限性检查的双精度副本产生 array；JSON 仍严格逐项验型。
        return self._matches(item, source) and (
            isinstance(item.vector, array) or FINITE_ROW.isinstance_python(item.vector)
        )

    def _covered(self, sources: dict[str, Row]) -> set[str]:
        """对当页已授权来源逐项判定。仅复用完整原文的数值合法性，不复用可见集。

        每次重查当前空间、版本和指纹，缺行或元数据不符直接交给选缺。
        进程冷启动、标记被逐出及原文变动均回读当页相应行，不能仅因标记
        不在就向厂商发送记忆。低维和 SQLite 仍走一次完整投影。
        """
        identifiers = list(sources)
        proofs = (
            self.store.vector_proofs(identifiers, self.space)
            if self.dimensions >= _DENSE_MIN_DIMENSIONS
            else None
        )
        if proofs is None:
            return {
                item.source_id
                for item in self.store.scan_vectors(identifiers, self.space)
                if self._valid(item, sources.get(item.source_id))
            }

        actor = self.store.actor
        scope = (actor.tenant_id, actor.user_id, self.space, self.dimensions)
        covered: set[str] = set()
        pending: list[str] = []
        for proof in proofs:
            source = sources.get(proof.source_id)
            if (
                source is None
                or proof.source_version != source["version"]
                or proof.fingerprint != source["fingerprint"]
            ):
                continue
            if validated.contains(validation_key(*scope, proof.source_id, proof.content_digest)):
                covered.add(proof.source_id)
            else:
                pending.append(proof.source_id)
        if pending:
            for item in self.store.scan_vectors(pending, self.space, certify=True):
                # 只跳过仓储已完成的数值检查，二次查询的来源、空间、版本、维数仍须重验。
                valid = self._matches if isinstance(item, CheckedOriginal) else self._valid
                if valid(item, sources.get(item.source_id)):
                    covered.add(item.source_id)
                    if item.content_digest is not None:
                        validated.remember(validation_key(*scope, item.source_id, item.content_digest))
        return covered

    def missing(self, catalog: Catalog, query: str, rerank: bool) -> tuple[Row, ...]:
        """未建索引的记录按问题词命中优先，同分按最近更新优先。

        两个外部阶段合计最多接触 24 条不同记忆。混合冷热时给已缓存命中
        预留最多一半名额，避免冷数据挤掉老记录；没有重排时缓存只在本地打分。
        只在下次明确授权的新问答继续补缺，不额外排队或独立收费重建。
        """
        terms = query_terms(query)
        heap: Heap = []
        cached = 0
        for offset, page in _groups(catalog, combine=self._combine_reads(), single_first=False):
            sources = {row["source_id"]: row for row in page}
            vectors = self._covered(sources)
            cached += len(vectors)
            for i, row in enumerate(page, offset):
                if row["source_id"] not in vectors:
                    title, text = row["title"].lower(), row["text"].lower()
                    score = sum(3 * (term in title) + (term in text) for term in terms)
                    _offer(heap, score, i, row)
        limit = OUTBOUND_LIMIT - min(cached, OUTBOUND_LIMIT // 2) if rerank else OUTBOUND_LIMIT
        return tuple(row for _, _, row in sorted(heap, reverse=True)[:limit])

    def rank(
        self, catalog: Catalog, query: tuple[float, ...], fresh: set[str], rerank: bool
    ) -> tuple[Row, ...]:
        """逐页精确比较全部匹配空间的向量。只让正相似度候选进入重排或引用。

        若重排会额外披露已缓存摘录，先保证最强候选可进入，再按剩余名额
        选择其余项；已在嵌入请求出现的行重复使用不扩大单次授权范围。
        """
        require(len(query) == self.dimensions, "invalid_index_vector")
        cosine = _Cosine(query, positive_only=True)
        heap: Heap = []
        try_prefix = False
        combine = self._combine_reads()
        min_preview = 16
        for offset, page in _groups(catalog, combine=combine, single_first=True):
            # SQL 的 IN 不保证返回顺序。同分必须沿用来源的全局序号；逐条算完
            # 即丢弃归一化副本，堆中只保留投影，避免同时持有整页的两套浮点数。
            ordered = {row["source_id"]: (i, row) for i, row in enumerate(page, offset)}
            identifiers = list(ordered)
            # 满堆分差落在前缀误差带内时，下一批直接精读，避免先搬运一遍
            # 不能区分名次的高位。此判断只能增加精读，绝不按分差淘汰候选。
            preview = try_prefix and cosine.cutoff > 0 and len(identifiers) >= min_preview
            if preview and combine:
                preview = max(entry[0] for entry in heap) - cosine.cutoff > _PREFIX_MARGIN
            if preview:
                prefixes = self.store.rank_prefixes(identifiers, self.space, self.dimensions)
                excluded = cosine.excluded(prefixes)
                # D/Z 和纯原文不传高位，仍必须精读；只有实际搬运的高位计入
                # 收益分母。用同一下限判两页只会多读，不会遗漏第二页的胜者。
                sent = sum(raw is not None for _, raw in prefixes) if combine else len(identifiers)
                try_prefix = sent > 0 and len(excluded) * 2 >= sent
                # 旧副本超过四分之三时，仅按前一批密度估计下一批的可读行数。
                # 短尾预计连八条都不到就直接精读，省掉低收益往返；密度突变
                # 最多多传若干完整向量，不能据此推定任一具体来源的存储格式。
                min_preview = 16
                if combine and sent and 4 * sent < len(identifiers):
                    min_preview = max(16, math.ceil(_MIN_SPLIT_ROWS * len(identifiers) / sent))
                del prefixes
                identifiers = [key for key in identifiers if key not in excluded]
            elif PREFIX_READ and self.dimensions >= SPLIT_MIN and not cosine.cutoff:
                try_prefix = True
            split_rows = 0
            for item in self.store.scan_vectors(identifiers, self.space):
                split_rows += isinstance(item, VectorRead) and item.split
                i, row = ordered[item.source_id]
                if not self._matches(item, row):
                    continue
                try:
                    score = cosine.score(item.vector)
                except (ProviderError, ValueError, OverflowError, TypeError):
                    continue
                if score > 0:
                    _offer(heap, score, i, row)
                    if len(heap) == OUTBOUND_LIMIT:
                        cosine.cutoff = heap[0][0]
            if not preview:
                # 旧副本可能集中在目录头。后续整批出现足够的 S 行时允许重新
                # 试读；零星 S 不值得额外一次往返。近分场景仍在下一批先查分差。
                if combine:
                    min_preview = 16
                    try_prefix = split_rows >= min(_MIN_SPLIT_ROWS, len(ordered))
                elif split_rows * 2 < len(ordered):
                    try_prefix = False
        chosen = []
        disclosed = set(fresh)
        for _, _, row in sorted(heap, reverse=True):
            key = row["source_id"]
            if rerank and key not in disclosed and len(disclosed) >= OUTBOUND_LIMIT:
                continue
            disclosed.add(key)
            chosen.append(row)
        return tuple(chosen)

    def _maintenance_rows(
        self, pending: dict[str, MaintenanceEntry], remaining: int
    ) -> Iterator[tuple[MemoryVector | VectorRead, bytes]]:
        """仅为待写或已驻留的行装配 ORM。混合页按原主键顺序合并两种投影。

        元数据页已经在本人锁内验源。不能预先按名额截断可写行，因为无效坐标或
        无法打包的行不会消耗名额。按原来的次序登记标记，避免改变超容量淘汰。
        """
        writable: list[str] = []
        checks: list[str] = []
        for key, entry in pending.items():
            if entry.resident or (remaining and (entry.absent or entry.legacy)):
                writable.append(key)
            else:
                checks.append(key)
        if not writable:
            if checks:
                yield from self.store.maintenance_checks(checks)
            return
        rows: dict[str, tuple[MemoryVector | VectorRead, bytes]] = {
            row.source_id: (row, token) for row, token in self.store.maintenance_vectors(writable)
        }
        if checks:
            rows.update({row.source_id: (row, token) for row, token in self.store.maintenance_checks(checks)})
        for key in pending:
            if key in rows:
                yield rows[key]

    def prune(self, scope: ConfirmedScope) -> int:
        """在本人维护锁内回收失效行，并逐批为旧库的有效向量补充本地副本。

        只在现有维护事务内操作，不重新嵌入或改变来源时间。每次最多新增
        256 份，达到上限仍继续回收；返回值只统计删除，失败随调用方回滚。
        """
        removed = 0
        if self.dimensions < _DENSE_MIN_DIMENSIONS or not self.store.supports_proofs:
            for page in self.store.vector_pages():
                sources = scope.read([item.source_id for item in page])
                invalid = tuple(
                    item.source_id for item in page if not self._valid(item, sources.get(item.source_id))
                )
                removed += self.store.invalidate_sources(invalid)
            return removed

        actor = self.store.actor
        partition = (actor.tenant_id, actor.user_id, self.space, self.dimensions)
        remaining = self.repair_limit
        self.verified_window = True
        for batch in self.store.maintenance_pages():
            sources = scope.read([entry.source_id for entry in batch])
            stale: list[str] = []
            pending: dict[str, MaintenanceEntry] = {}
            for entry in batch:
                key = entry.source_id
                # 即使所有坐标均已校验，撤权、过期、来源或模型变化仍须立即回收。
                # 用尽写名额后仍检查冷行，不能让后续页的坏坐标逃过清理。
                if not self._current(entry, sources.get(key)):
                    stale.append(key)
                elif (
                    entry.resident
                    or (remaining and (entry.absent or entry.legacy))
                    or not validated.contains(validation_key(*partition, key, entry.content_digest))
                ):
                    pending[key] = entry

            # 只有全批无需回读、回收、补写才可作为下一事务扩窗的成本样本。
            if stale or pending:
                self.verified_window = False
            legacy_ids: list[str] = []
            for item, token in self._maintenance_rows(pending, remaining):
                key = item.source_id
                # 只读行已在解析原文时严格验数值，仅复核来源和维度；可写对象
                # 必须按原规则验证驱动返回值，不把转换出的浮点列表写回或用于排名。
                valid = self._matches if isinstance(item, VectorRead) else self._valid
                if not valid(item, sources.get(key)):
                    stale.append(key)
                    continue
                # 只登记这次实际验过的原文摘要，不用上一条 SQL 的投影代签。
                # 即使外层事务回滚，标记也不会让旧内容或其他主体获得授权。
                validated.remember(validation_key(*partition, key, token))
                flags = pending[key]
                if remaining and (flags.absent or flags.legacy):
                    assert isinstance(item, MemoryVector)
                    # 同一行只消耗一个写名额。写入新副本时触发器会顺带维护摘要；
                    # 仅缺摘要的旧行按页更新，避免每一条单发一条 SQL。
                    packed = pack_vector(item.vector) if flags.absent else None
                    if packed is not None:
                        item.packed = packed
                        remaining -= 1
                    elif flags.legacy:
                        legacy_ids.append(item.source_id)
                        remaining -= 1
            self.store.refresh_digests(legacy_ids)
            removed += self.store.invalidate_sources(tuple(stale))
        self.repairs_left = remaining
        return removed
