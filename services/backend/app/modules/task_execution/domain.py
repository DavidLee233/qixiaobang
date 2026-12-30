"""纯业务值对象及执行边界，不依赖 ORM、HTTP 或厂商 SDK。

来源正文只在工作项内存中出现；持久意图记录引用和指纹。来源/同意代次变化
不能通过重新同意或同 ID 新版本使旧任务复活。未知执行与明确失败分开。
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .intelligence import Context

from app.providers.common import ObjectRef, public_url

KINDS = {"report", "meeting", "intelligence", "voice"}
VOICE_MAX_DURATION_MS = 60_000
MEETING_MAX_SOURCES = 24
MEETING_SEGMENT_MAX_MS = 300_000
MEETING_MAX_DURATION_MS = 7_200_000
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120


class ExecutionError(Exception):
    """安全业务错误；接线层映射 status/code，不向客户端返回来源或上游异常。"""

    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


def require(condition: bool, code: str, status: int = 409) -> None:
    if not condition:
        raise ExecutionError(code, status)


def now() -> datetime:
    return datetime.now(UTC)


def digest(value: object) -> str:
    """稳定摘要用于并发/来源检测；不是正文存储，也不是授权凭证。"""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SourceRef:
    kind: str
    id: str
    version: int

    def __post_init__(self) -> None:
        require(
            self.kind in {"message", "document", "meeting", "profile", "memory", "web", "audio", "topic"},
            "invalid_source",
            422,
        )
        require(isinstance(self.id, str) and 0 < len(self.id) <= 100, "invalid_source", 422)
        require(type(self.version) is int and self.version > 0, "invalid_source_version", 422)

    def view(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id, "version": self.version}


@dataclass(frozen=True, slots=True)
class Source:
    """主模块授权后构造；observed_at 是来源时间，location 是段落/消息定位。

    音频只接受受控 ObjectRef，不接受路径或任意 URL。speaker 标签只在 ASR
    结果中保留，不解释为身份。读取来源时必须同时检查企业、本人和实际可见性。
    """

    ref: SourceRef
    title: str = field(repr=False)
    content: str = field(repr=False)
    observed_at: datetime
    location: str
    audio: ObjectRef | None = None
    duration_ms: int | None = None
    url: str | None = field(default=None, repr=False)
    fetched_at: datetime | None = None

    def __post_init__(self) -> None:
        require(isinstance(self.ref, SourceRef), "invalid_source", 422)
        require(
            self.observed_at.tzinfo is not None and self.observed_at.utcoffset() is not None,
            "invalid_source_time",
            422,
        )
        require(isinstance(self.content, str) and len(self.content) <= 65536, "source_too_large", 422)
        require(isinstance(self.title, str) and len(self.title) <= 512, "invalid_source", 422)
        require(isinstance(self.location, str) and 0 < len(self.location) <= 512, "invalid_source", 422)
        if self.ref.kind == "audio":
            require(isinstance(self.audio, ObjectRef), "invalid_audio", 422)
            assert self.audio is not None
            require(
                str(self.audio.object_id) == self.ref.id and self.audio.version == self.ref.version,
                "invalid_audio",
                422,
            )
            require(self.audio.media_type.startswith("audio/"), "invalid_audio", 422)
            # 初次选材只确认所有权和ready元数据，不在HTTP事务里读WAV。None明确表示
            # 尚未校验；worker事务外探测后才能领取预算，不能把它当0或自报时长。
            require(
                self.duration_ms is None
                or (type(self.duration_ms) is int and 0 < self.duration_ms <= 86400000),
                "invalid_audio",
                422,
            )
        else:
            require(
                bool(self.content.strip()) and self.audio is None and self.duration_ms is None,
                "invalid_source",
                422,
            )
        if self.url is not None:
            public_url(self.url)
        if self.fetched_at is not None:
            require(
                self.fetched_at.tzinfo is not None and self.fetched_at.utcoffset() is not None,
                "invalid_source_time",
                422,
            )
        require(self.ref.kind != "web" or self.url is not None, "web_source_requires_url", 422)

    def metadata(self, source_id: str) -> dict[str, Any]:
        return {
            "source_id": source_id,
            **self.ref.view(),
            "title": self.title,
            "observed_at": self.observed_at.isoformat(),
            "location": self.location,
            "url": self.url,
            **({"fetched_at": self.fetched_at.isoformat()} if self.fetched_at is not None else {}),
        }


@dataclass(frozen=True, slots=True)
class Snapshot:
    """capture 的授权快照；policy_stamp 必含相关开关/主题/权限版本。

    consent_stamp 必含同意记录 ID、版本、状态，不能只用布尔值。capture 不可
    使用旧缓存，且应拒绝撤回、注销、停用身份、来源删除和情报关闭。
    """

    consent_stamp: str = field(repr=False)
    policy_stamp: str = field(repr=False)
    sources: tuple[Source, ...] = field(repr=False)
    watch_topics: tuple[str, ...] = field(default=(), repr=False)
    intelligence_context: tuple["Context", ...] = field(default=(), repr=False)
    change_rule: str = "legacy"

    def validate_for(self, kind: str, refs: tuple[SourceRef, ...]) -> None:
        require(bool(self.consent_stamp) and bool(self.policy_stamp), "authorization_missing")
        from .intelligence import Context

        require(
            isinstance(self.change_rule, str)
            and self.change_rule in {"legacy", "evidence-v1", "baseline-v1"},
            "invalid_change_rule",
            422,
        )
        require(
            isinstance(self.intelligence_context, tuple)
            and len(self.intelligence_context) <= 4
            and all(isinstance(item, Context) for item in self.intelligence_context),
            "invalid_context",
            422,
        )
        require(
            kind == "intelligence" or (not self.intelligence_context and self.change_rule == "legacy"),
            "invalid_context",
            422,
        )
        require(
            len({(item.kind, item.source_id) for item in self.intelligence_context})
            == len(self.intelligence_context),
            "invalid_context",
            422,
        )
        # 主题是判断范围而非证据，不分配可引用的source_id。显式上界同时限制
        # Prompt与预算；不能截断后悄悄漏掉用户启用的方向。
        require(
            isinstance(self.watch_topics, tuple)
            and len(self.watch_topics) <= 64
            and all(isinstance(t, str) and 0 < len(t.strip()) <= 500 for t in self.watch_topics),
            "invalid_watch_topics",
            422,
        )
        require(tuple(source.ref for source in self.sources) == refs, "source_version_changed")
        require(0 < len(refs) <= 64 and len(set(refs)) == len(refs), "invalid_sources", 422)
        require(sum(len(s.content.encode("utf-8")) for s in self.sources) <= 65536, "sources_too_large", 422)
        if kind in {"meeting", "voice"}:
            require(
                1 <= len(self.sources) <= (MEETING_MAX_SOURCES if kind == "meeting" else 1)
                and all(source.ref.kind == "audio" for source in self.sources),
                "meeting_requires_audio",
                422,
            )
            if kind == "meeting" and len(self.sources) > 1:
                # sources 的顺序就是有效采集时间线；暂停空档不补时。时长只取服务端
                # PCM 探测证据，尚未探测的 None 不能变成零来通过预算或发送准入。
                # 旧单源允许在10MiB/24h内导入；读取与执行继续沿原规则，避免
                # 新多段限制使历史合法会议、分享和记忆来源突然失效。不会自动切分。
                require(
                    all(
                        s.duration_ms is None or s.duration_ms <= MEETING_SEGMENT_MAX_MS for s in self.sources
                    ),
                    "meeting_segment_duration_exceeded",
                    422,
                )
                require(
                    sum(s.duration_ms or 0 for s in self.sources) <= MEETING_MAX_DURATION_MS,
                    "meeting_duration_exceeded",
                    422,
                )
            if kind == "voice" and self.sources[0].duration_ms is not None:
                # 时长只来自服务器真实PCM探测记录；客户端没有可写入的时长字段。
                # 初始None允许排队，但领取/外发前必须由三段式预检补齐可信值。
                require(
                    self.sources[0].duration_ms <= VOICE_MAX_DURATION_MS,
                    "voice_duration_exceeded",
                    422,
                )
        else:
            require(all(s.ref.kind != "audio" for s in self.sources), "text_sources_required", 422)

    def fingerprint(self, *, pending_audio: bool = False) -> str:
        return digest(
            {
                "consent": self.consent_stamp,
                "policy": self.policy_stamp,
                **({"watch_topics": self.watch_topics} if self.watch_topics else {}),
                **(
                    {"intelligence_context": [item.signature() for item in self.intelligence_context]}
                    if self.intelligence_context
                    else {}
                ),
                **({"change_rule": self.change_rule} if self.change_rule != "legacy" else {}),
                "sources": [
                    {
                        **s.metadata(f"s{i}"),
                        "content_digest": digest(s.content),
                        "audio": None
                        if s.audio is None
                        else {"media_type": s.audio.media_type, "size_bytes": s.audio.size_bytes},
                        "duration_ms": None if pending_audio and s.audio is not None else s.duration_ms,
                    }
                    for i, s in enumerate(self.sources, 1)
                ],
            }
        )


@dataclass
class Run:
    """模块私有持久意图；workspace task ID 直接作为 ID，不生成第二个用户任务。"""

    id: str
    kind: str
    title: str = field(repr=False)
    request_key: str = field(repr=False)
    sources: tuple[SourceRef, ...] = field(repr=False)
    provider_key: str | None
    dedupe_scope: str = "default"
    status: str = "blocked"
    version: int = 1
    attempt: int = 0
    stage: str = "report"
    fingerprint: str | None = field(default=None, repr=False)
    error_code: str | None = "external_provider_not_connected"
    retry_allowed: bool = True
    lease_token: str | None = field(default=None, repr=False)
    lease_until: datetime | None = None
    dispatched: bool = False
    usage_state: str = "not_sent"
    result: dict[str, Any] | None = field(default=None, repr=False)
    checkpoint: dict[str, Any] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Work:
    """领取后的短期内存对象；没有 Session、凭据、可执行工具或客户端身份。"""

    task_id: str
    lease_token: str = field(repr=False)
    stage: str
    provider_key: str
    title: str = field(repr=False)
    snapshot: Snapshot = field(repr=False)
    checkpoint: dict[str, Any] | None = field(default=None, repr=False)
    max_output_tokens: int = 4096
    # 由已持久的Run构造，不接受HTTP覆盖。尾部默认值保持旧测试/调用方兼容；
    # voice借用transcribe协议阶段但没有minutes阶段，预算必须据此区分任务用途。
    kind: str = ""
    # 仅用于 worker 在许可事务提交后、调用前再次拒绝过期工作。数据库中的租约
    # 才是授权依据；旧调用者不传此字段也不能绕过 authorize/finalize 的持久校验。
    lease_until: datetime | None = None

    @property
    def audio_index(self) -> int:
        """从持久检查点确定下一段，客户端、提供方均不能指定或推进此游标。

        旧单源/voice Work 默认仍取第零段。每完成一段即保存检查点、清许可并
        重新排队，下一次领取才获得新的 Work/租约；不能循环复用一次发送授权。
        """
        if self.stage != "transcribe" or self.kind != "meeting" or self.checkpoint is None:
            return 0
        index = self.checkpoint.get("completed_sources", 0)
        require(type(index) is int and 0 <= index < len(self.snapshot.sources), "invalid_checkpoint")
        assert isinstance(index, int)
        return index


@dataclass(frozen=True)
class Outcome:
    payload: dict[str, Any] = field(repr=False)
    usage: dict[str, Any]


class ObservedFailure(ExecutionError):
    """提供方已返回计量但正文不合格；费用事实不能随解析异常丢失。

    仅保留白名单数值，不保留原响应、正文或凭据；是否可靠/超额由账务端口再验。
    """

    def __init__(self, usage: dict[str, Any]):
        super().__init__("invalid_provider_result", 422)
        self.usage = usage


class RejectedBeforeExecution(Exception):
    """仅受信适配器可声明明确未执行；超时/断线/任意异常不得转换成此异常。

    用于厂商明确拒绝且适配器能证明未接受执行的情况。不表示确认零费用，
    不触发自动重投；有限人工重试仍需重新检查来源与同意代次。
    """

    def __init__(self) -> None:
        super().__init__("provider_rejected_before_execution")
