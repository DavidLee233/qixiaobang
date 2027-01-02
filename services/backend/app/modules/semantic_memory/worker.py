"""语义编排组合根：领取→预留→装配→许可→事务外一次发送→独立结算。

每个阶段都有原账本预留和许可；embedding可靠用量结算后才能重排，任何未知
都停止，不降级、不自动重试。不把客户端或正文放到持久任务或Redis。
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any
from sqlalchemy.orm import Session
from app.core import Principal
from app.operations import context
from app.modules.task_execution.domain import ExecutionError, now, require
from app.providers.adapters.semantic import SemanticObservedError
from app.providers.common import ProviderError, Usage
from app.providers.retrieval import EmbeddingRequest, EmbeddingResult, RerankRequest, RerankResult
from .application import EMBED, RERANK, Recall, Work, chunk, embedding_request


def execute(
    factory: Callable[[], Session],
    actor: Principal,
    parent_id: str,
    query: str,
    guard: Callable[[Session], bool],
    *,
    runtime: Any = None,
    set_context: Callable[[Session, Principal], object] = context,
    clock: Callable[[], datetime] = now,
) -> list[dict[str, Any]]:
    def service(session: Session) -> Recall:
        set_context(session, actor)
        return Recall(session, actor, runtime, clock)

    def abort(work: Work, code: str) -> None:
        with factory() as session, session.begin():
            recall = service(session)
            row = recall.store.get(work.id)
            if row is not None and row.status == "running":
                recall.abort(row, code)

    with factory() as session, session.begin():
        work = service(session).prepare(parent_id, query, guard)
    if work is None:
        raise ExecutionError("semantic_attempt_unavailable")
    if isinstance(work, list):
        return work

    def send(work: Work, stage: str, request: EmbeddingRequest | RerankRequest) -> Any:
        # 只有配置/契约失败能证明在许可前未发出；数据库异常交上层回滚恢复。
        try:
            with factory() as session, session.begin():
                recall = service(session)
                charge = recall.begin(work, stage, request, guard)
            with factory() as session, session.begin():
                clients = service(session).accounting.resolve_custom(charge)
                client = getattr(clients, "embedding" if stage == EMBED else "rerank", None)
                require(client is not None, "semantic_not_configured")
                assert client is not None
            with factory() as session, session.begin():
                permit = service(session).authorize(work, charge, guard)
                require(permit is not None, "semantic_source_changed")
                assert permit is not None
        except (ExecutionError, ProviderError):
            abort(work, "semantic_before_send_failed")
            raise ExecutionError("semantic_before_send_failed") from None
        # 提交等待和进程暂停都可能耗尽许可。此时数据库里已标为可能发送，
        # 按在途任务保留核对，禁止释放后重投；不能用新日额度重签旧许可。
        require(permit.valid_at(clock()), "semantic_permit_expired")
        result: EmbeddingResult | RerankResult | None = None
        usage: Usage | None = None
        error = None
        try:
            # 所有Session在此之前关闭；注入的合成端口同样必须遵守此边界。
            result = client.embed(request) if stage == EMBED else client.rerank(request)
            usage = result.usage
            require(
                isinstance(result, EmbeddingResult if stage == EMBED else RerankResult),
                "semantic_invalid_result",
            )
            result.validate_for(request)
        except SemanticObservedError as exc:
            usage, error = exc.usage, "semantic_invalid_result"
        except Exception:
            error = "semantic_execution_failed"
        # 注入端口与真实适配器遵守同一契约；坏计量对象不能绕过原账本的未知
        # 收口，也不能在提交阶段抛属性错误，留下一个看似仍在运行的尝试。
        if not isinstance(usage, Usage):
            usage, error = None, "semantic_execution_failed"
        with factory() as session, session.begin():
            valid = service(session).complete(work, charge, usage, error, guard)
        if not valid:
            raise ExecutionError("semantic_result_unavailable")
        return result

    try:
        if not work.count:
            selected: list[int] = []
        else:
            request, missing = embedding_request(work)
            response = send(work, EMBED, request)
            fresh = dict(zip(missing, response.vectors[1:], strict=True))
            with factory() as session, session.begin():
                work = service(session).save_and_rank(work, fresh, response.vectors[0], guard)
            selected = list(range(len(work.ranked)))
            if selected and work.routes[RERANK] is not None:
                candidates = tuple(
                    chunk(
                        work,
                        work.ranked[i]["source_id"],
                        work.ranked[i]["title"] + "\n" + work.ranked[i]["text"],
                    )
                    for i in selected
                )
                response = send(work, RERANK, RerankRequest(work.query, candidates, min(3, len(candidates))))
                mapping = {
                    candidate.chunk_id: position
                    for candidate, position in zip(candidates, selected, strict=True)
                }
                prior = {position: order for order, position in enumerate(selected)}
                selected = [
                    mapping[c.chunk_id]
                    for c in sorted(response.candidates, key=lambda c: (-c.score, prior[mapping[c.chunk_id]]))
                ]
            selected = selected[:3]
        with factory() as session, session.begin():
            output = service(session).finish(work, selected, guard)
        require(output is not None, "semantic_source_changed")
        assert output is not None
        return output
    except (ExecutionError, ProviderError):
        abort(work, "semantic_result_unavailable")
        raise ExecutionError("semantic_result_unavailable") from None
