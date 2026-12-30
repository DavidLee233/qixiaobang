"""情报判断的纯规则：上下文不是外部证据，模型声明不是已验证事实。

此模块无数据库、网络和厂商依赖。evidence-v1 是可审计的保守技术门槛：
结构与引文定位、关注词匹配、前后网页时间顺序及规范化证据去重。它不证明
网页真实、语义因果或经营建议正确，不能替代真实质量评测。legacy 保持旧任务。
"""

from collections import Counter
from dataclasses import dataclass, field
import re
import unicodedata
from typing import Any

from .domain import Snapshot, digest, require


@dataclass(frozen=True)
class Context:
    """授权门面返回的有界私有背景；只在工作项内存出现，不持久化摘录正文。

    source_id/version/fingerprint 含原始材料与来源代次，必须参与授权指纹。
    c 编号与事实来源 s 编号分开，禁止把记忆中的值当成外部变化前值。
    """

    source_id: str
    version: int
    kind: str
    owner_id: str = field(repr=False)
    title: str = field(repr=False)
    locator: str
    fingerprint: str = field(repr=False)
    text: str = field(repr=False)

    def __post_init__(self) -> None:
        require(
            isinstance(self.kind, str) and self.kind in {"company_profile", "memory"}, "invalid_context", 422
        )
        require(type(self.version) is int and self.version > 0, "invalid_context", 422)
        require(
            all(
                isinstance(value, str) and value for value in (self.source_id, self.locator, self.fingerprint)
            )
            and isinstance(self.text, str),
            "invalid_context",
            422,
        )
        require(
            len(self.text.encode("utf-8")) <= (3500 if self.kind == "company_profile" else 1500),
            "context_too_large",
            422,
        )

    def metadata(self, context_id: str) -> dict[str, Any]:
        # 公开结果只含定位，不复制私有值、所有者或授权摘要。发送模型时另外加入text。
        return {
            "context_id": context_id,
            "kind": self.kind,
            "source_id": self.source_id,
            "version": self.version,
            "title": self.title,
            "locator": self.locator,
        }

    def signature(self) -> dict[str, Any]:
        return {
            **self.metadata(""),
            "owner_id": self.owner_id,
            "fingerprint": self.fingerprint,
            "text_digest": digest(self.text),
        }


def normalized(value: str) -> str:
    """兼容字符、大小写和空白的技术规范化；不把它宣称为语义相似度。"""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def terms(topics: tuple[str, ...]) -> tuple[str, ...]:
    """仅从授权关注方向本地提词；不从私有上下文生成公开搜索关键词。"""
    result: list[str] = []
    for topic in topics:
        for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_-]+", normalized(topic)):
            if len(word) > 1:
                result.append(word)
                if re.fullmatch(r"[\u3400-\u9fff]+", word):
                    result.extend(word[i : i + 2] for i in range(len(word) - 1))
    return tuple(dict.fromkeys(result))[:256]


def text(value: Any, maximum: int) -> str:
    require(
        isinstance(value, str) and 0 < len(value.strip()) <= maximum and "\x00" not in value,
        "invalid_provider_result",
        422,
    )
    assert isinstance(value, str)
    return value


def validate(snapshot: Snapshot, payload: dict[str, Any]) -> None:
    """严格区分协议坏响应和可判为不提醒的低证据候选；坏响应仍保留可靠用量。

    可解析但找不到引文/时间/相关性的条目交judge抑制，不能当模型故障自动重试。
    未知字段、类型或引用ID拒绝整个结果，不接受模型自带URL/规则版本/预算。
    """
    require(set(payload) == {"no_update", "items"}, "invalid_provider_result", 422)
    items = payload["items"]
    require(
        type(payload["no_update"]) is bool and isinstance(items, list) and len(items) <= 64,
        "invalid_provider_result",
        422,
    )
    require(payload["no_update"] == (not items), "invalid_provider_result", 422)
    sources = {f"s{i}" for i in range(1, len(snapshot.sources) + 1)}
    contexts = {f"c{i}" for i in range(1, len(snapshot.intelligence_context) + 1)}
    for item in items:
        require(
            isinstance(item, dict)
            and set(item)
            == {
                "event_key",
                "summary",
                "source_ids",
                "context_ids",
                "change_type",
                "quotes",
                "before",
                "after",
            },
            "invalid_provider_result",
            422,
        )
        text(item["event_key"], 200)
        text(item["summary"], 8192)
        require(
            isinstance(item["change_type"], str)
            and item["change_type"] in {"new_event", "fact_change", "unchanged", "insufficient"},
            "invalid_provider_result",
            422,
        )
        for key, allowed, minimum in (("source_ids", sources, 1), ("context_ids", contexts, 0)):
            refs = item[key]
            require(
                isinstance(refs, list)
                and minimum <= len(refs) <= len(allowed)
                and all(isinstance(ref, str) and ref in allowed for ref in refs),
                "invalid_provider_result",
                422,
            )
            require(len(set(refs)) == len(refs), "invalid_provider_result", 422)
        quotes = item["quotes"]
        require(isinstance(quotes, list) and len(quotes) <= 8, "invalid_provider_result", 422)
        for quote in quotes:
            require(
                isinstance(quote, dict) and set(quote) == {"source_id", "text"},
                "invalid_provider_result",
                422,
            )
            require(
                isinstance(quote["source_id"], str) and quote["source_id"] in item["source_ids"],
                "invalid_provider_result",
                422,
            )
            text(quote["text"], 1000)
        for key in ("before", "after"):
            if item[key] is not None:
                text(item[key], 200)


def reason(snapshot: Snapshot, item: dict[str, Any]) -> str | None:
    """返回固定抑制原因；不把私有背景当事实、引文或变化前值。"""
    if item["change_type"] in {"unchanged", "insufficient"}:
        return "no_verifiable_change"
    sources = {f"s{i}": source for i, source in enumerate(snapshot.sources, 1)}
    quotes = item["quotes"]
    # 每个声称的事实引用都须有可在对应原文逐字定位的引文；不做宽松改写匹配。
    if (
        not quotes
        or any(len(q["text"].strip()) < 2 or q["text"] not in sources[q["source_id"]].content for q in quotes)
        or {q["source_id"] for q in quotes} != set(item["source_ids"])
    ):
        return "quote_not_located"
    # 只在实际引文匹配关注方向，模型自行添加的摘要相关词不能刷过相关性。
    if not any(term in normalized(q["text"]) for term in terms(snapshot.watch_topics) for q in quotes):
        return "outside_watch_scope"
    if item["change_type"] == "new_event":
        return None if item["before"] is None and item["after"] is None else "invalid_comparison"
    before, after = item["before"], item["after"]
    if before is None or after is None or normalized(before) == normalized(after):
        return "invalid_comparison"
    # 必须是两份不同URL且发布时间严格递增的公开网页，用户消息/私有记忆不能
    # 当时间序列。引用文字包含前/后值只是定位门槛，不证明数值具有同一业务口径。
    for old in quotes:
        first = sources[old["source_id"]]
        if before not in old["text"] or first.ref.kind != "web":
            continue
        for new in quotes:
            second = sources[new["source_id"]]
            if (
                after in new["text"]
                and second.ref.kind == "web"
                and first.url != second.url
                and first.observed_at < second.observed_at
            ):
                return None
    return "comparison_not_located"


def event_signature(snapshot: Snapshot, item: dict[str, Any]) -> str:
    """规范化证据签名不受模型标题/event_key、网页内部UUID或上下文版本影响。

    同一URL原文被重新采集也不能只换标题再次提醒；真正内容/前后值变化可产生
    新签名。不是跨网站或同义改写的语义去重，保留后续质量评测边界。
    """
    sources = {f"s{i}": source for i, source in enumerate(snapshot.sources, 1)}
    evidence = sorted(
        {
            (sources[q["source_id"]].url or sources[q["source_id"]].location, normalized(q["text"]))
            for q in item["quotes"]
        }
    )
    return digest(
        {
            "rule": "evidence-v1",
            "change_type": item["change_type"],
            "quotes": evidence,
            "before": None if item["before"] is None else normalized(item["before"]),
            "after": None if item["after"] is None else normalized(item["after"]),
        }
    )


def judge(snapshot: Snapshot, payload: dict[str, Any]) -> dict[str, Any]:
    """生成可解释的技术判断投影；尚未做持久去重，不在纯规则层产生副作用。"""
    validate(snapshot, payload)
    accepted: list[dict[str, Any]] = []
    suppressed: Counter[str] = Counter()
    for item in payload["items"]:
        rejected = reason(snapshot, item)
        if rejected:
            suppressed[rejected] += 1
        else:
            accepted.append(item)
    return {
        "no_update": not accepted,
        "items": accepted,
        "judgment": {
            "rule_version": "evidence-v1",
            "considered": len(payload["items"]),
            "accepted": len(accepted),
            "suppressed": dict(suppressed),
            "context_sources": [
                item.metadata(f"c{i}") for i, item in enumerate(snapshot.intelligence_context, 1)
            ],
        },
    }
