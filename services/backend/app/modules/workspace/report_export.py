"""报告导出编排：短事务认证/捕获、事务外渲染、短事务重新认证/验源。

输出只在内存存在，不缓存文件或自动发布分享。版本/摘要绑定同一份预览，
排版期间发生退出、停用、删源或版本变化时销毁结果；不持数据库锁排版，
失败不写任务/账本。PDF 与 TXT 共用当前授权投影，避免文本旁路失效保护。
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from .application import Workspace
from .domain import require
from .meeting_pdf_render import render_report_pdf
from .report_sharing import ReportSharing
from .task_flow import TaskFlow


def render_report_text(document: dict[str, Any]) -> bytes:
    """纯文本副本不解释标记、不包含内部定位；字符原样保留供 PDF 缺字时使用。"""
    lines = [
        "企小帮 · 报告",
        document["title"],
        f"报告版本：{document['report_version']}",
        f"生成时间：{document['generated_at']}",
        "AI 生成内容，请核对事实。",
        "",
    ]
    for section in document["sections"]:
        lines.extend(
            [section["heading"], section["body"], "依据片段：" + "、".join(section["source_ids"]), ""]
        )
    lines.append("引用版本")
    for source in document["sources"]:
        lines.append(
            f"{source['source_id']} · {source['label']} · 版本 {source['version']} · 观察时间：{source['observed_at']}"
        )
    value = "\n".join(lines).encode("utf-8")
    require(len(value) <= 270 * 1024, 422, "report_document_too_large", "文本副本过大")
    return value


class ReportExport:
    def __init__(
        self,
        factory: Callable[[], Session],
        identify: Callable[[Session, str], Principal],
        set_context: Callable[[Session, Principal], Workspace],
        pdf_renderer: Callable[[dict[str, Any]], bytes] = render_report_pdf,
        text_renderer: Callable[[dict[str, Any]], bytes] = render_report_text,
    ):
        self.factory, self.identify, self.set_context = factory, identify, set_context
        self.pdf_renderer, self.text_renderer = pdf_renderer, text_renderer

    def _capture(
        self,
        session: Session,
        token: str,
        identifier: str,
        version: int,
        digest: str,
        archived: bool = False,
    ) -> tuple[Principal, dict[str, Any]]:
        """每个独立事务均验证当前会话，并在本人锁下读取确切版本的有效成果。"""
        actor = self.identify(session, token)
        ws = self.set_context(session, actor)
        preview = ReportSharing(TaskFlow(session, actor, ws)).preview(identifier, version, archived)
        require(preview["digest"] == digest, 409, "report_preview_changed", "报告已变化，请重新打开详情")
        return actor, preview["document"]

    def read(
        self, token: str, identifier: str, version: int, digest: str, format: str, archived: bool = False
    ) -> bytes:
        """只选择本地渲染端口；不把用户指定格式映射任意函数、路径或外部地址。"""
        require(format in {"pdf", "txt"}, 422, "invalid_format", "请选择 PDF 或文本导出")
        with self.factory() as session, session.begin():
            actor, document = self._capture(session, token, identifier, version, digest, archived)
        value = (self.pdf_renderer if format == "pdf" else self.text_renderer)(document)
        with self.factory() as session, session.begin():
            current, _ = self._capture(session, token, identifier, version, digest, archived)
            require(current == actor, 403, "identity_changed", "身份已变化，请重新打开报告")
        return value
