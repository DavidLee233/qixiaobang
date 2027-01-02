"""企业目标、实际值、预警和决策草稿。仅做确定性计算，所有写入共用认证请求事务。"""

from datetime import UTC, datetime
from hashlib import sha256
import json
from typing import Any
from unicodedata import normalize
from uuid import uuid4

from app.modules.matters.public import create_draft
from app.modules.workspace.matter_sources import intelligence_signal
from .domain import evaluate, analyze, draft
from .infrastructure import Repository, MetricError
from .models import Metric, Origin
from .schemas import Create, Update, Analysis, Generate, Observation

DEFINITION = ("name", "direction", "period_start", "period_end", "unit")
VALUES = ("target", "actual", "threshold", "source")


def digest(*parts: object) -> str:
    """规范 JSON 保留字段边界，数据库不存客户端请求键或原始情报研判理由。"""
    return sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def project(record: Metric) -> dict[str, Any]:
    row = {field: getattr(record, field) for field in (*DEFINITION, *VALUES, "id", "version")}
    return {**row, **evaluate(row)}


class Metrics:
    def __init__(self, repo: Repository):
        self.repo = repo

    def listing(self, page: int, size: int, risk: str | None) -> dict[str, Any]:
        self.repo.authorize()
        result = self.repo.page(page, size, risk)
        result["items"] = [project(x) for x in result["items"]]
        return result

    def read(self, identifier: str) -> dict[str, Any]:
        self.repo.authorize()
        history = [project(x) for x in self.repo.revisions(identifier)]
        links = self.repo.links(identifier)
        return {
            **history[0],
            "history": history,
            "links": [x for x in links if x["version"] <= history[0]["version"]],
        }

    def current(self, identifier: str, version: int) -> Metric:
        record = self.repo.revisions(identifier, latest=True)[0]
        if record.version != version:
            raise MetricError(409, "metric_changed", "指标已更新，请刷新后重新核对")
        return record

    def observe(self, identifier: str, body: Observation) -> dict[str, Any]:
        """业务系统推送实绩。以指定历史版还原不可由来源改写的字段，再复用
        save 的幂等及上锁后版本校验：重投原包可读回，迟到的新事件不会覆盖人工作业。
        """
        self.repo.authorize(write=True)
        base = self.repo.at_version(identifier, body.version)
        if (body.unit, body.period_start, body.period_end) != (base.unit, base.period_start, base.period_end):
            raise MetricError(409, "metric_scope_mismatch", "单位或期间不匹配，请核对数据来源")
        update = Update(
            target=base.target,
            threshold=base.threshold,
            actual=body.actual,
            version=body.version,
            confirmed=body.confirmed,
            source=body.source,
            request_key=body.request_key,
        )
        return self.save(identifier, update)

    def save(self, identifier: str | None, body: Create | Update) -> dict[str, Any]:
        """新建固化周期和口径；调整只追加数值版本。重试返回现状，不重复写入历史。"""
        repo = self.repo
        repo.authorize(write=True)
        intent = digest(repo.uid, body.request_key)
        fingerprint = digest("save", identifier, body.model_dump())
        previous = repo.replay(intent, fingerprint)
        if previous:
            return self.read(previous.id)
        if isinstance(body, Create):
            identifier = str(uuid4())
            series = digest(normalize("NFKC", body.name).casefold().strip())
            repo.lock("series:" + series)
            repo.check_series(series, body.unit, body.direction)
            definition = body.model_dump(include=set(DEFINITION))
            version = 1
        else:
            assert identifier is not None
            repo.lock("row:" + identifier)
            old = self.current(identifier, body.version)
            definition = {k: getattr(old, k) for k in DEFINITION}
            series, version = old.series, old.version + 1
        facts = {**definition, **body.model_dump(include=set(VALUES))}
        repo.append(
            Metric(
                **facts,
                tenant_id=repo.tenant,
                id=identifier,
                version=version,
                series=series,
                risk=evaluate(facts)["risk"],
                intent=intent,
                digest=fingerprint,
                created_at=datetime.now(UTC),
            )
        )
        return self.read(identifier)

    def _analysis(self, row: dict[str, Any], context: dict[str, Any]) -> dict[str, str]:
        """每次分析和转卡都重验本人情报；历史摘要、前端预览不能作为有效的来源凭证。"""
        signal = intelligence_signal(
            self.repo.session, self.repo.actor, context["intelligence_id"], context["intelligence_version"]
        )
        return analyze(row, context, signal)

    def preview(self, identifier: str, body: Analysis) -> dict[str, str]:
        self.repo.authorize()
        row = project(self.current(identifier, body.version))
        return self._analysis(row, body.model_dump(exclude={"version"}))

    def generate(self, identifier: str, body: Generate) -> dict[str, Any]:
        """限定本人同指标版本的一张草稿。冲突回滚整个事务，绝不留下无关联的事项。
        重试只读本人已生成事项的状态，不能拿旧请求再次取私有情报或生成第二份卡片。
        """
        repo = self.repo
        repo.authorize(write=True)
        intent = digest(repo.uid, body.request_key)
        fingerprint = digest("generate", identifier, body.model_dump())
        prior = repo.replay(intent, fingerprint)
        if isinstance(prior, Origin):
            for link in repo.links(identifier):
                if link["matter_id"] == prior.matter_id:
                    return link
            raise MetricError(404, "metric_link_missing", "关联事项已不可见")
        repo.lock("row:" + identifier)
        row = project(self.current(identifier, body.version))
        if any(x["version"] == body.version for x in repo.links(identifier)):
            raise MetricError(409, "metric_link_exists", "本版已有决策卡，请刷新查看")
        context = body.model_dump(exclude={"version", "confirmed", "request_key"}, exclude_none=True) or None
        insight = self._analysis(row, context) if context else None
        mid = create_draft(repo.session, repo.actor, draft(row, context, insight))
        repo.append(
            Origin(
                tenant_id=repo.tenant,
                id=identifier,
                version=body.version,
                owner_id=repo.uid,
                intent=intent,
                digest=fingerprint,
                matter_id=mid,
            )
        )
        return {"matter_id": mid, "matter_version": 1, "status": "draft", "version": body.version}
