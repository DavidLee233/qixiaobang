"""音频不可变值对象与事务外文件校验，不依赖ORM、会话或外部服务。

Manifest只由商业门面在双权属查询后创建；分片定位不是公开下载能力，禁止返回
HTTP/队列/日志。检查只在worker短事务全部退出后执行，最多聚合10MiB，不落地
第二份文件。数据摘要用于发现存储损坏，不替代再次查询所有者和处理授权。
"""

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
from io import BytesIO
import json
import struct
import wave

from app.providers.common import ObjectRef
from .domain import CommerceError
from .storage import FileStore

AUDIO_LIMIT = 10 * 1024 * 1024
VALIDATION_VERSION = "pcm-wav-v1"


@dataclass(frozen=True)
class AudioManifest:
    tenant_id: str = field(repr=False)
    owner_id: str = field(repr=False)
    ref: ObjectRef = field(repr=False)
    title: str = field(repr=False)
    created_at: datetime
    parts: tuple[tuple[int, str, int], ...] = field(repr=False)

    def stamp(self) -> str:
        """包含实际有序分片的确定摘要；ready对象不可换片，标题不充当授权依据。"""
        return hashlib.sha256(
            json.dumps(
                [
                    self.tenant_id,
                    self.owner_id,
                    str(self.ref.object_id),
                    self.ref.version,
                    self.ref.size_bytes,
                    self.parts,
                ],
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class CheckedAudio:
    manifest: AudioManifest = field(repr=False)
    data: bytes = field(repr=False)
    duration_ms: int
    content_digest: str = field(repr=False)


def inspect_audio(manifest: AudioManifest) -> CheckedAudio:
    """只读真实帧数和有界PCM字节；不采用文件名、自报时长或仅WAV头部。

    不持有Session或数据库锁。删除并发导致文件缺失时固定失败；读成功后仍需
    回到短事务重验授权及manifest，不能把曾读取到字节当永久授权。
    """
    if not 0 < manifest.ref.size_bytes <= AUDIO_LIMIT:
        raise CommerceError("AUDIO_FORMAT_UNSUPPORTED", 422)
    store = FileStore(manifest.tenant_id, manifest.owner_id)
    data = bytearray()
    try:
        for _, key, expected in manifest.parts:
            block = store.read(key)
            if len(block) != expected or len(data) + len(block) > manifest.ref.size_bytes:
                raise CommerceError("FILE_NOT_READY", 404)
            data.extend(block)
        if len(data) != manifest.ref.size_bytes:
            raise CommerceError("FILE_NOT_READY", 404)
        if (
            data[:4] != b"RIFF"
            or data[8:12] != b"WAVE"
            or int.from_bytes(data[4:8], "little") + 8 != len(data)
        ):
            # 与协议适配器同一输入边界，不能已取得付费许可后才发现RIFF尾部拼接。
            raise CommerceError("AUDIO_FORMAT_UNSUPPORTED", 422)
        with wave.open(BytesIO(data), "rb") as audio:
            frames, rate = audio.getnframes(), audio.getframerate()
            channels, width = audio.getnchannels(), audio.getsampwidth()
            if (
                audio.getcomptype() != "NONE"
                or rate <= 0
                or not 0 < frames <= rate * 86400
                or not 1 <= channels <= 8
                or width not in {1, 2, 3, 4}
            ):
                raise CommerceError("AUDIO_FORMAT_UNSUPPORTED", 422)
            expected = frames * channels * width
            if len(audio.readframes(frames)) != expected:
                raise CommerceError("AUDIO_FORMAT_UNSUPPORTED", 422)
            duration = max(1, (frames * 1000 + rate - 1) // rate)
    except (OSError, EOFError, wave.Error, OverflowError, ValueError, struct.error):
        raise CommerceError("AUDIO_FORMAT_UNSUPPORTED", 422) from None
    return CheckedAudio(manifest, bytes(data), duration, hashlib.sha256(data).hexdigest())
