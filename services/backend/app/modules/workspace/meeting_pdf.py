"""PDF 交付编排：认证/来源短事务 → 事务外排版 → 再认证/重验短事务。

与音频回听使用相同边界，禁止拿着行锁做字体排版。仅在所见版本、内容与身份
均未变化时交付内存 PDF，不写文件、发布链接、调用模型或操作账本。
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from .application import Workspace
from .domain import require
from .meeting_sharing import MeetingSharing
from .meeting_pdf_render import render_meeting_pdf
from .task_flow import TaskFlow


class MeetingPDF:
    def __init__(
        self,
        factory: Callable[[], Session],
        identify: Callable[[Session, str], Principal],
        set_context: Callable[[Session, Principal], Workspace],
        renderer: Callable[[dict[str, Any]], bytes] = render_meeting_pdf,
    ):
        self.factory, self.identify, self.set_context, self.renderer = (
            factory,
            identify,
            set_context,
            renderer,
        )

    def _capture(
        self,
        session: Session,
        token: str,
        identifier: str,
        version: int,
        digest: str,
        include_transcript: bool,
    ) -> tuple[Principal, dict[str, Any]]:
        """每次独立验证当前会话；重登、停用、撤回、删源及版本漂移均不能沿用许可。"""
        actor = self.identify(session, token)
        ws = self.set_context(session, actor)
        preview = MeetingSharing(TaskFlow(session, actor, ws)).preview(identifier, include_transcript)
        require(
            preview["version"] == version and preview["digest"] == digest,
            409,
            "meeting_preview_changed",
            "会议已变化，请重新预览",
        )
        return actor, preview["document"]

    def read(
        self, token: str, identifier: str, version: int, digest: str, include_transcript: bool = False
    ) -> bytes:
        """外部排版失败不提交任何业务变更；重验失败不会返回半份 PDF。"""
        with self.factory() as session, session.begin():
            actor, document = self._capture(session, token, identifier, version, digest, include_transcript)
        value = self.renderer(document)
        with self.factory() as session, session.begin():
            current, _ = self._capture(session, token, identifier, version, digest, include_transcript)
            require(current == actor, 403, "identity_changed", "身份已变化，请重新打开会议")
        return value
