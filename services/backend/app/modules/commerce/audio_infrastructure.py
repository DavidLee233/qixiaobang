"""会议音频的SQL门面：所有操作参与调用方短事务，绝不读取音频文件。

只返回明确双权属的ready不可变分片；检查结果仅由受信worker提交。保存前复核
manifest，已保存的时长/字节摘要不可覆盖；读取时重新匹配manifest，不能因缓存
仍存在而绕过源删除。失效缓存可保留最小摘要，不保留正文/文件路径/密钥。
"""

from typing import Any
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import Principal
from app.providers.common import ObjectRef
from .application import Commerce
from .audio import AUDIO_LIMIT, VALIDATION_VERSION, AudioManifest, CheckedAudio
from .domain import CommerceError
from .models import AudioProbe, Chunk, PrivateFile


class MeetingAudio:
    def __init__(self, session: Session, actor: Principal):
        self.svc = Commerce(session, actor, "meeting-audio")

    def plan(self, file_id: str) -> AudioManifest:
        """无文件IO的读取计划；不取账户锁，删除竞争由保存/发送前再验收口。"""
        row = self.svc.s.scalar(
            select(PrivateFile)
            .where(
                *self.svc._scope(PrivateFile),
                PrivateFile.id == file_id,
                PrivateFile.state == "ready",
                PrivateFile.purpose == "audio",
                PrivateFile.size_bytes <= AUDIO_LIMIT,
            )
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise CommerceError("FILE_NOT_READY", 404)
        if not row.name.lower().endswith(".wav"):
            raise CommerceError("AUDIO_FORMAT_UNSUPPORTED", 422)
        parts = tuple(
            (chunk.index, chunk.storage_key, chunk.size_bytes)
            for chunk in self.svc.s.scalars(
                select(Chunk)
                .where(*self.svc._scope(Chunk), Chunk.file_id == file_id)
                .order_by(Chunk.index)
                .execution_options(populate_existing=True)
            )
        )
        if (
            not parts
            or [part[0] for part in parts] != list(range(len(parts)))
            or sum(part[2] for part in parts) != row.size_bytes
            or any(not 0 < part[2] <= row.chunk_bytes for part in parts)
        ):
            raise CommerceError("FILE_NOT_READY", 404)
        return AudioManifest(
            self.svc.actor.tenant_id,
            self.svc.actor.user_id,
            ObjectRef(UUID(file_id), 1, "audio/wav", row.size_bytes),
            row.name,
            row.created_at,
            parts,
        )

    def probe(self, file_id: str) -> AudioProbe | None:
        return self.svc.s.scalar(
            select(AudioProbe)
            .where(*self.svc._scope(AudioProbe), AudioProbe.file_id == file_id)
            .execution_options(populate_existing=True)
        )

    def remember(self, checked: CheckedAudio) -> None:
        """调用方先锁workspace本人scope；同一owner串行，重复校验只读不覆盖。

        任何存储内容变化都明确冲突；不能把新的帧时长静默替换已经冻结的预算。
        本方法没有commit，任务检查失败时由调用方回滚，分片原件保持不动。
        """
        current = self.plan(str(checked.manifest.ref.object_id))
        if current != checked.manifest:
            raise CommerceError("AUDIO_SOURCE_CHANGED", 409)
        old = self.probe(str(current.ref.object_id))
        values = (current.stamp(), checked.content_digest, checked.duration_ms, VALIDATION_VERSION)
        if old is not None:
            if (old.manifest_digest, old.content_digest, old.duration_ms, old.validator) != values:
                raise CommerceError("AUDIO_CONTENT_CHANGED", 409)
            return
        self.svc.s.add(
            AudioProbe(
                file_id=str(current.ref.object_id),
                tenant_id=current.tenant_id,
                owner_id=current.owner_id,
                manifest_digest=values[0],
                content_digest=values[1],
                duration_ms=values[2],
                validator=values[3],
            )
        )
        self.svc.s.flush()

    def reference(self, file_id: str) -> dict[str, Any]:
        """创建/展示仅查元数据；未检查时长为None，不造1ms或信任客户端输入。"""
        manifest = self.plan(file_id)
        probe = self.probe(file_id)
        if probe is not None and (
            probe.manifest_digest != manifest.stamp() or probe.validator != VALIDATION_VERSION
        ):
            raise CommerceError("AUDIO_SOURCE_CHANGED", 409)
        return {
            "ref": manifest.ref,
            "duration_ms": None if probe is None else probe.duration_ms,
            "title": manifest.title,
            "created_at": manifest.created_at,
        }
