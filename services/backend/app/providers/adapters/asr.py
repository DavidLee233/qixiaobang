"""受控 WAV 转写适配器，仅声明 openai_audio_verbose 这一明确协议。

兼容服务必须支持 multipart、verbose_json 和分段时间戳；具体模型由运营显式
配置，本实现不推断厂商或型号，也不宣称支持其它 JSON/流式/说话人协议。
调用方负责来源授权、可信时长/版本快照、预算和发送前复核，且必须先提交事务。
本模块不读环境、数据库、路径或 URL，不负责事务拆分、计费、重试或远程取消。
超时及传输中断不能证明上游未执行；费用不明应交应用层核对，不能据此免费重投。
"""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from io import BytesIO
import json
import time
import wave

import httpx

from app.providers.common import ErrorCode, ObjectRef, ProviderError, Usage, check, text
from app.providers.media import ASRObservedError, ASRProvider, ASRRequest, ASRResult, TranscriptSegment

from ._http import MAX_RESPONSE_BYTES, ConnectionConfig, Sender, _status, json_object, sender_for

# 与当前受控文件门面的 10 MiB 限额一致；是本实现的内存/出站护栏，非厂商配额。
# ref 先检查，回调返回后再检查实际长度；回调自身也必须有界，不能先无界读入内存。
MAX_AUDIO_BYTES = 10 * 1024 * 1024
_PROTOCOL = "openai_audio_verbose"
_WAV_TYPES = frozenset({"audio/wav", "audio/x-wav", "audio/wave"})


@dataclass(frozen=True, slots=True)
class ASRAdapterConfig(ConnectionConfig):
    """继承全部 HTTPS、精确域名、密钥及 60 秒上限；model_id 必填且无默认值。

    构造仅校验快照，不解析 DNS、不读取音频、不探测供应商。未知协议立即拒绝，
    不回退聊天或其它转写格式。api_key/base_url 沿用基类的 repr 隐藏约定。
    """

    protocol: str = _PROTOCOL

    def __post_init__(self) -> None:
        ConnectionConfig.__post_init__(self)
        if self.protocol != _PROTOCOL:
            raise ProviderError(ErrorCode.UNSUPPORTED)


def build_asr(
    config: ASRAdapterConfig,
    read_audio: Callable[[ObjectRef], bytes],
    sender: Sender | None = None,
) -> ASRProvider:
    """纯装配：回调只在 transcribe 内消费受权 ObjectRef，不接受路径/URL。

    read_audio 是受信基础设施能力，须绑定当前已授权音频及版本并有界读取；它
    不是来自 HTTP 的任意函数。适配器仅核对媒体/字节，不替代调用方的租户权限、
    摘要与时长证明。正式 sender 唯一复用现有 PinnedSender，不新增直连客户端。
    """
    check(isinstance(config, ASRAdapterConfig) and callable(read_audio))
    return _AudioVerbose(config, read_audio, sender)


class _AudioVerbose:
    def __init__(
        self, config: ASRAdapterConfig, read_audio: Callable[[ObjectRef], bytes], sender: Sender | None
    ) -> None:
        self._config = config
        self._read_audio = read_audio
        self._sender = sender_for(config, sender)

    def transcribe(self, request: ASRRequest) -> ASRResult:
        """读取一次、单次 POST；所有响应路径均关闭资源，不缓存音频或原始响应。

        本地校验和解析也计入总截止；阻塞网络的硬截止仍由 PinnedSender 执行。
        回调失败不会发请求，回调异常中的路径/对象信息不能进入公开错误。上游
        错误正文从不读取，未知状态不变成成功或零费用；retryable 不授权自动重试。
        """
        check(isinstance(request, ASRRequest))
        if request.audio.media_type not in _WAV_TYPES:
            raise ProviderError(ErrorCode.UNSUPPORTED)
        check(request.audio.size_bytes <= MAX_AUDIO_BYTES)
        started = time.monotonic()

        def remaining() -> float:
            budget = self._config.timeout_seconds - (time.monotonic() - started)
            if budget <= 0:
                raise ProviderError(ErrorCode.TIMEOUT)
            return budget

        try:
            audio = self._read_audio(request.audio)
        except ProviderError as exc:
            raise ProviderError(exc.code, retryable=exc.retryable) from None
        except Exception:
            raise ProviderError(ErrorCode.INVALID_REQUEST) from None
        _validate_wav(request.audio, audio)

        try:
            remaining()
            outgoing = httpx.Request(
                "POST",
                self._config.base_url.rstrip("/") + "/audio/transcriptions",
                headers={
                    "Authorization": "Bearer " + self._config.api_key,
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                data={
                    "model": self._config.model_id,
                    "language": request.language,
                    "response_format": "verbose_json",
                    "timestamp_granularities[]": "segment",
                },
                # 固定名称/类型；ObjectRef、真实文件名、源路径和业务标识均不外发。
                files={"file": ("audio.wav", audio, "audio/wav")},
            )
            with self._sender(outgoing, timeout=remaining()) as response, closing(response):
                remaining()
                _status(response.status_code)
                check(
                    response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    == "application/json",
                    result=True,
                )
                check(
                    response.headers.get("content-encoding", "identity").strip().lower() == "identity",
                    result=True,
                )
                # 即使 Content-Length 缺失/伪小也按累计原始字节限流，禁止解压膨胀。
                raw = bytearray()
                for chunk in response.iter_raw():
                    remaining()
                    check(len(raw) + len(chunk) <= MAX_RESPONSE_BYTES, result=True)
                    raw.extend(chunk)
                remaining()
                try:
                    result = _parse_result(bytes(raw), request)
                except ASRObservedError:
                    # 正文失败同样可能消耗完整解析预算。超时优先保持未知，不能
                    # 因 usage 在解析中途已读到，就让超时携带已知计量凭证。
                    remaining()
                    raise
                remaining()
                return result
        except ASRObservedError as exc:
            # 保留安全的计量子类型，避免通用错误清洗将合法已知量抹除。
            raise ASRObservedError(exc.audio_ms) from None
        except ProviderError as exc:
            raise ProviderError(exc.code, retryable=exc.retryable) from None
        except (httpx.TimeoutException, TimeoutError):
            raise ProviderError(ErrorCode.TIMEOUT) from None
        except (httpx.TransportError, OSError):
            raise ProviderError(ErrorCode.UNKNOWN_OUTCOME) from None
        except (ValueError, TypeError, RecursionError, UnicodeError, DecimalException, OverflowError):
            raise ProviderError(ErrorCode.INVALID_RESULT) from None
        except Exception:
            # 受信传输的意外异常也可能发生在受理之后，不能泄漏异常或擅自重投。
            raise ProviderError(ErrorCode.UNKNOWN_OUTCOME) from None


def _validate_wav(ref: ObjectRef, audio: bytes) -> None:
    """核对内存 PCM WAV，不打开路径、不解码其它音频，也不生成可信时长快照。

    必须实际包含所声明的 PCM 帧；扩展名/MIME 或仅 RIFF 魔数不能证明格式。
    完整字节长度含 RIFF 头及元数据，防止回调返回截断或拼接后的另一份内容。
    """
    check(isinstance(audio, bytes) and 0 < len(audio) == ref.size_bytes <= MAX_AUDIO_BYTES)
    check(audio[:4] == b"RIFF" and audio[8:12] == b"WAVE")
    check(int.from_bytes(audio[4:8], "little") + 8 == len(audio))
    try:
        with wave.open(BytesIO(audio), "rb") as wav:
            frames = wav.getnframes()
            check(wav.getcomptype() == "NONE" and frames > 0 and wav.getframerate() > 0)
            frame_size = wav.getnchannels() * wav.getsampwidth()
            check(frames * frame_size <= len(audio))
            check(len(wav.readframes(frames)) == frames * frame_size)
    except Exception:
        # WAV 来自不可信字节；标准库对坏 chunk 也可能抛出 struct/seek 等异常，
        # 统一收口为输入错误，不暴露解码器信息，也不能误记为上游已经受理。
        raise ProviderError(ErrorCode.INVALID_REQUEST) from None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """嵌套对象也拒绝重复键，避免时间戳或计费用量出现多种解释。"""
    result: dict[str, object] = {}
    for key, value in pairs:
        check(key not in result, result=True)
        result[key] = value
    return result


def _seconds_to_ms(value: object, *, maximum: int) -> int:
    """从原始 JSON 数字精确转换，不经过 float、不按上下文精度取整。

    JSON 小数由 Decimal 直接解析；数字字符串、bool、缺失、非有限值、负值和
    非整数毫秒均拒绝。按十进制元组移动小数点避免 Decimal 默认 28 位精度
    把恶意长尾舍成整数；先限幅再转 int，不构造巨大整数/分母。
    """
    check(type(value) in (int, Decimal), result=True)
    assert isinstance(value, (int, Decimal))
    seconds = Decimal(value)
    check(seconds.is_finite() and seconds >= 0, result=True)
    parts = seconds.as_tuple()
    assert isinstance(parts.exponent, int)
    millis = Decimal((parts.sign, parts.digits, parts.exponent + 3))
    check(0 <= millis <= maximum and millis == millis.to_integral_value(), result=True)
    return int(millis)


def _parse_result(raw: bytes, request: ASRRequest) -> ASRResult:
    """只输出端口白名单；输入 duration 与实际计费 usage 严格分离。

    先复用 json_object 的对象/错误/非标准数字检查。共享 helper 当前按 float
    解码且未查重复键，因此本地再从原字节精确解码；不修改其它适配器的行为。
    两次解析均受统一 1 MiB 上限约束，不将任何原始响应保存在提供方实例中。
    """
    json_object(raw)
    data = json.loads(raw.decode("utf-8"), parse_float=Decimal, object_pairs_hook=_unique_object)
    # 必须先验证计量，再解析正文。转写结构无效不代表供应商未处理音频；只有
    # 本身合法的计量可用于原有结算。计量失败发生在正文 try 之外，不会被包装
    # 成带已知量的异常；未知量也不拿输入 duration 或分段长度补算。
    amount = None
    usage = data.get("usage")
    check(usage is None or isinstance(usage, dict), result=True)
    if isinstance(usage, dict) and usage.get("type") == "duration" and "seconds" in usage:
        if usage["seconds"] is not None:
            amount = _seconds_to_ms(usage["seconds"], maximum=10**15)
    observed = Usage("audio_ms", amount)
    try:
        return _parse_transcript(data, request, observed)
    except (ProviderError, ValueError, TypeError, UnicodeError, DecimalException, OverflowError):
        if amount is not None:
            raise ASRObservedError(amount) from None
        raise ProviderError(ErrorCode.INVALID_RESULT) from None


def _parse_transcript(data: dict[str, object], request: ASRRequest, usage: Usage) -> ASRResult:
    """计量已独立核验；正文/时戳/排序失败不能抹除已知费用，也不能放行正文。"""
    rows = data.get("segments")
    check(isinstance(rows, list) and len(rows) <= 10000, result=True)
    assert isinstance(rows, list)
    segments = []
    for row in rows:
        check(isinstance(row, dict), result=True)
        assert isinstance(row, dict)
        content = row.get("text")
        text(content, 32768, empty=True, result=True)
        assert isinstance(content, str)
        content.encode("utf-8")
        segments.append(
            TranscriptSegment(
                _seconds_to_ms(row.get("start"), maximum=request.duration_ms),
                _seconds_to_ms(row.get("end"), maximum=request.duration_ms),
                content,
            )
        )

    if "duration" in data:
        # 可选的输入时长只作结构/授权边界检查，绝不能成为计费量的后备来源。
        _seconds_to_ms(data["duration"], maximum=request.duration_ms)
    result = ASRResult(tuple(segments), usage)
    result.validate_for(request)
    return result
