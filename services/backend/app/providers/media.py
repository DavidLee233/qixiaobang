"""解析/OCR/ASR 契约：只传受控引用，任务与清理归应用层，外部取消不等于回滚。"""

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable
from uuid import UUID

from .common import ErrorCode, ObjectRef, ProviderError, Usage, check, identifier, integer, sequence, text


@dataclass(frozen=True, slots=True)
class ParseRequest:
    source: ObjectRef
    idempotency_key: UUID

    def __post_init__(self) -> None:
        check(isinstance(self.source, ObjectRef) and isinstance(self.idempotency_key, UUID))


@dataclass(frozen=True, slots=True)
class ProviderJob:
    """供应商任务标识为受控不透明标签；unknown 不得伪装失败后重投计费任务。"""

    job_id: str = field(repr=False)
    state: str

    def __post_init__(self) -> None:
        identifier(self.job_id)
        check(
            isinstance(self.state, str)
            and self.state in {"queued", "running", "completed", "failed", "cancelled", "unknown"},
            result=True,
        )


@dataclass(frozen=True, slots=True)
class ParsedBlock:
    content: str = field(repr=False)
    page: int
    paragraph: int | None = None
    table: int | None = None

    def __post_init__(self) -> None:
        text(self.content, 65536, empty=True, result=True)
        integer(self.page, 1, 10000, result=True)
        for location in (self.paragraph, self.table):
            if location is not None:
                integer(location, 1, 100000, result=True)


@dataclass(frozen=True, slots=True)
class ParseResult:
    source: ObjectRef
    blocks: tuple[ParsedBlock, ...] = field(repr=False)
    usage: Usage = Usage("page")

    def __post_init__(self) -> None:
        check(isinstance(self.source, ObjectRef), result=True)
        sequence(self.blocks, ParsedBlock, 10000, empty=True)
        check(sum(len(b.content) for b in self.blocks) <= 1048576, result=True)
        check(isinstance(self.usage, Usage), result=True)

    def validate_for(self, request: ParseRequest) -> None:
        check(self.source == request.source, result=True)


@runtime_checkable
class DocumentParserProvider(Protocol):
    """提交、查询、取结果分离；应用层持久关联 source/version 和幂等键。

    未 completed 时取结果应报 invalid_result；删除原件后的结果拒绝与临时文件
    清理需由后续任务/适配器实现，端口本身不产生文件。job_id 每次仍需归属校验。
    """

    def submit(self, request: ParseRequest) -> ProviderJob: ...
    def status(self, job_id: str) -> ProviderJob: ...
    def result(self, job_id: str) -> ParseResult: ...
    def cancel(self, job_id: str) -> bool: ...


class UploadDocumentParser(Protocol):
    """适配受控字节提交与按批次轮询的云解析；调用者负责授权和持久任务状态。"""

    def submit(self, request: ParseRequest, data: bytes) -> ProviderJob: ...
    def poll(self, request: ParseRequest, job_id: str) -> ProviderJob | ParseResult: ...


@runtime_checkable
class OcrProvider(Protocol):
    """OCR 独立声明媒体类型；上传完成不代表已识别，返回页/段落/表格位置。"""

    def recognize(self, request: ParseRequest) -> ParseResult: ...


@dataclass(frozen=True, slots=True)
class ASRRequest:
    audio: ObjectRef
    duration_ms: int
    language: str = "zh"

    def __post_init__(self) -> None:
        check(isinstance(self.audio, ObjectRef))
        check(self.audio.media_type.startswith("audio/"))
        integer(self.duration_ms, 1, 86400000)
        identifier(self.language)


@dataclass(frozen=True, slots=True)
class TranscriptSegment:
    start_ms: int
    end_ms: int
    content: str = field(repr=False)
    speaker_label: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        integer(self.start_ms, 0, 86400000, result=True)
        integer(self.end_ms, self.start_ms + 1, 86400000, result=True)
        text(self.content, 32768, empty=True, result=True)
        if self.speaker_label is not None:
            text(self.speaker_label, 128, result=True)


@dataclass(frozen=True, slots=True)
class ASRResult:
    """说话人标签不是身份；允许不同说话人时间重叠，但不能越过授权音频长度。"""

    segments: tuple[TranscriptSegment, ...] = field(repr=False)
    usage: Usage = Usage("audio_ms")

    def __post_init__(self) -> None:
        sequence(self.segments, TranscriptSegment, 10000, empty=True)
        check(sum(len(s.content) for s in self.segments) <= 1048576, result=True)
        check(isinstance(self.usage, Usage), result=True)

    def validate_for(self, request: ASRRequest) -> None:
        check(all(s.end_ms <= request.duration_ms for s in self.segments), result=True)
        check(
            tuple(s.start_ms for s in self.segments) == tuple(sorted(s.start_ms for s in self.segments)),
            result=True,
        )


@runtime_checkable
class ASRProvider(Protocol):
    def transcribe(self, request: ASRRequest) -> ASRResult: ...


class ASRObservedError(ProviderError):
    """完整响应已证明合法计量，但转写正文无效的公共端口错误。

    仅额外携带只读 audio_ms，不存供应商正文、请求、密钥或原始异常。错误码和
    文案固定为 INVALID_RESULT，retryable 默认 False。调用方应先于通用
    ProviderError 捕获本类，将计量交回原有结算/超额核对规则，不能恢复正文或
    据此自动重试；应用层只依赖本端口，无须反向导入具体协议适配器。

    构造允许 None 表达未知；已知值必须为严格非负整数且不超过 Usage 上限。
    适配器只有在响应完整、计量自身合法且解析未超时的情况下才能携带已知量；
    不完整响应、无效计量和解析后的截止超时都不能提升为已知费用凭证。
    """

    __slots__ = ("_audio_ms",)

    def __init__(self, audio_ms: int | None) -> None:
        # 复用端口对非 bool/整数/非负/限额的验证，不接受任意对象或数字字符串。
        Usage("audio_ms", audio_ms)
        super().__init__(ErrorCode.INVALID_RESULT)
        self._audio_ms = audio_ms

    @property
    def audio_ms(self) -> int | None:
        """经过验证的计量；公开只读，避免调用方误写入未经验证的数据。"""
        return self._audio_ms

    def __repr__(self) -> str:
        return "ASRObservedError(code='invalid_result')"
