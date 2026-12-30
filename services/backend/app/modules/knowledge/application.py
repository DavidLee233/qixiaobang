"""材料生命周期用例：显式确认与范围、权限、版本竞争、检索预算。

服务端从认证主体派生 tenant/owner/author，不能由正文改变；公司读为同企业，
写只限 admin。仓储实现权限过滤、作用域锁、正文/块的同事务传播，不自行提交。
"""

from __future__ import annotations

from typing import Any
from .domain import (
    MAX_RESULTS,
    MAX_RESULT_CHARS,
    chunks,
    fingerprint,
    query_terms,
    require,
    validate_material,
)
from .ports import Store
from .retrieval import Candidate, RetrievalRanking, RetrievalSnapshot, VectorRetrieval


class Knowledge:
    def __init__(
        self,
        store: Store,
        role: str,
        *,
        retrieval: VectorRetrieval | None = None,
        subject: tuple[str, str] = ("", ""),
    ):
        self.store, self.role = store, role
        self.retrieval, self.subject = retrieval, subject

    def writable(self, scope: str) -> None:
        require(
            scope != "company" or self.role == "admin",
            403,
            "company_admin_required",
            "仅企业管理员可修改公司材料",
        )
        self.store.guard(company=scope == "company")

    def create(self, title: str, content: str, kind: str, scope: str, confirmed: bool) -> dict[str, Any]:
        """确认后才保存材料；本方法不解析文件、不读取 URL，也不触发外部处理。"""
        require(confirmed is True, 422, "confirmation_required", "请确认材料内容与使用范围后再入库")
        validate_material(title, content, kind, scope)
        blocks = chunks(content)
        self.writable(scope)
        return self.store.add(title, content, kind, scope, blocks)

    def get(self, document_id: str) -> dict[str, Any]:
        return self.store.get(document_id)

    def list_documents(self, scope: str | None, page: int, page_size: int) -> dict[str, Any]:
        require(scope in {None, "private", "company"}, 422, "invalid_scope", "请选择私有或公司范围")
        self.pagination(page, page_size)
        return self.store.page(scope, page, page_size)

    @staticmethod
    def pagination(page: int, page_size: int) -> None:
        require(
            type(page) is int and page >= 1 and type(page_size) is int and 1 <= page_size <= 100,
            422,
            "invalid_page",
            "分页参数不合法",
        )

    def revisions(self, document_id: str, page: int, page_size: int) -> dict[str, Any]:
        self.pagination(page, page_size)
        self.get(document_id)
        return self.store.revisions(document_id, page, page_size)

    def current_for_write(self, document_id: str, version: int) -> dict[str, Any]:
        """先取个人锁，再取公司锁，再重读文档行；版本检查必须发生在锁后。"""
        row = self.get(document_id)
        self.writable(row["scope"])
        row = self.store.get(document_id, locked=True)
        require(
            type(version) is int and row["version"] == version,
            409,
            "version_conflict",
            "材料已变更，请刷新后重新确认",
        )
        return row

    def edit(
        self, document_id: str, version: int, title: str, content: str, kind: str, confirmed: bool
    ) -> dict[str, Any]:
        require(confirmed is True, 422, "confirmation_required", "请确认修订内容后保存")
        row = self.current_for_write(document_id, version)
        require(row["status"] == "active", 409, "document_inactive", "材料已停用，请新建确认后的材料")
        validate_material(title, content, kind, row["scope"])
        return self.store.revise(document_id, title, content, kind, chunks(content))

    def deactivate(self, document_id: str, version: int) -> dict[str, Any]:
        row = self.current_for_write(document_id, version)
        return row if row["status"] == "inactive" else self.store.deactivate(document_id)

    def delete(self, document_id: str, version: int) -> dict[str, Any]:
        self.current_for_write(document_id, version)
        return self.store.delete(document_id)

    def retrieve(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """处理检索先锁并核对同意，再按策略召回；不全库拉入内存。

        默认最多 5 块，允许 1..8 块；每块完整保留原定位与散列。总量超过 6000
        字时跳过后续超预算块，避免截断正文却沿用整块定位和散列造成来源歧义。
        默认 SQL 关键词排名不变；显式本地基线对授权后的有界候选计算向量。
        """
        require(
            type(limit) is int and 1 <= limit <= MAX_RESULTS, 422, "invalid_limit", "每次检索须为 1 至 8 块"
        )
        terms = query_terms(query)
        if self.retrieval is not None:
            # 任意注入的提供方不能置于 guard 锁内；只允许内置纯 CPU 基线。
            # 不在这里提交调用方事务，外部适配器必须使用公开的三步事务边界。
            require(
                VectorRetrieval.supports_sync(self.retrieval),
                409,
                "retrieval_requires_detached",
                "此检索策略须在事务外计算",
            )
            snapshot = self.prepare_retrieval(query, limit)
            ranking = self.retrieval.rank(snapshot)
            return self.finish_retrieval(snapshot, ranking)
        self.store.guard(company=True)
        return self.budget(self.store.search(terms, limit))

    @staticmethod
    def budget(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """沿用原摘录上限，完整保留定位/指纹；超预算块跳过而不截断正文。"""
        results: list[dict[str, Any]] = []
        total = 0
        for row in rows:
            if total + len(row["text"]) <= MAX_RESULT_CHARS:
                results.append(row)
                total += len(row["text"])
        return results

    def prepare_retrieval(self, query: str, limit: int = 5) -> RetrievalSnapshot:
        """第一步：持守卫锁取当前授权候选。返回后由调用方结束事务再执行提供方。

        无关键词的标点查询不读取候选、不执行提供方，但仍核对处理同意。
        不自动提交；写入/回滚仍由现有请求或 worker 用例管理。
        """
        require(self.retrieval is not None, 409, "retrieval_not_configured", "尚未装配向量检索策略")
        assert self.retrieval is not None
        require(
            type(limit) is int and 1 <= limit <= MAX_RESULTS, 422, "invalid_limit", "每次检索须为 1 至 8 块"
        )
        terms = query_terms(query)
        self.store.guard(company=True)
        rows = self.store.candidates(self.retrieval.candidate_limit) if terms else []
        return RetrievalSnapshot(
            *self.subject,
            query,
            tuple(Candidate.from_row(row) for row in rows),
            self.retrieval.spec,
            self.retrieval.binding,
            limit,
        )

    def check_snapshot(self, snapshot: RetrievalSnapshot) -> None:
        """快照只能由取候选时的主体及同一模型空间消费；它不替代实时授权。"""
        require(
            self.retrieval is not None
            and self.subject == (snapshot.tenant_id, snapshot.user_id)
            and self.retrieval.binding == snapshot.binding
            and self.retrieval.spec == snapshot.spec,
            409,
            "retrieval_snapshot_mismatch",
            "检索快照与当前主体或策略不一致",
        )

    def finish_retrieval(
        self, snapshot: RetrievalSnapshot, ranking: RetrievalRanking
    ) -> list[dict[str, Any]]:
        """第三步：新事务重验同意、权属、来源活动状态/版本/位置/指纹。

        任一选中来源过期则整批弃用，不能把旧正文用于输出、降级或补生成。
        排名只允许唯一且有界的候选下标，实际正文始终来自服务器冻结候选。
        外发前调用者仍须使用既有 validate_refs 最近事务重验；不延长授权寿命。
        """
        self.check_snapshot(snapshot)
        require(
            ranking.ticket == snapshot.ticket
            and len(ranking.positions) <= snapshot.limit
            and all(type(i) is int and 0 <= i < len(snapshot.candidates) for i in ranking.positions)
            and len(set(ranking.positions)) == len(ranking.positions),
            502,
            "invalid_retrieval_ranking",
            "检索排名不符合当前候选范围",
        )
        self.store.guard(company=True)
        selected = [snapshot.candidates[i] for i in ranking.positions]
        # 引用有效并不等于临时正文完整。适配器只能提交排名，不能让被替换的
        # 快照正文借用原引用的指纹通过核对；不一致时整批弃用，禁止补生成。
        if not all(
            fingerprint(candidate.text) == candidate.fingerprint and self.store.valid_ref(candidate.ref())
            for candidate in selected
        ):
            return []
        return self.budget([candidate.row() for candidate in selected])

    def validate_refs(self, refs: list[dict[str, Any]]) -> bool:
        """仅接收来源元数据，不接受正文；重新核对权限、活动状态、当前版本与块。

        这是外发前的当前事务核对，不承诺提交后长期授权；调用者外发前须再次
        核对，失效应停止使用来源而不是凭旧内容重新生成。空引用集合合法。
        """
        if not isinstance(refs, list) or len(refs) > MAX_RESULTS:
            return False
        self.store.guard(company=True)
        for ref in refs:
            if not isinstance(ref, dict) or "text" in ref or "content" in ref:
                return False
            if (
                ref.get("kind") != "knowledge"
                or type(ref.get("version")) is not int
                or not all(
                    isinstance(ref.get(key), str)
                    for key in ("source_id", "locator", "fingerprint", "owner_id")
                )
            ):
                return False
            if not self.store.valid_ref(ref):
                return False
        return True
