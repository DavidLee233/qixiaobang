"""会议与报告共用的 PDF 基础设施：只收已授权投影，不读数据库或网络。

ReportLab 使用随服务打包的 OFL 字体；不能依赖 NAS 系统字体、HTML 浏览器、
远程图片或对象路径。所有文本转义，不解释用户标记或自动生成可点击外链。
输入、页数和输出均有上限；缺字明确失败，不能交付悄悄丢失中文的会议副本。
"""

from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import Any
from xml.sax.saxutils import escape
import json

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from .domain import WorkspaceError, require

MAX_PDF_BYTES = 4 * 1024 * 1024
MAX_PAGES = 80
FONT_ROOT = Path(__file__).resolve().parents[2] / "assets" / "fonts"
_RENDER_LOCK = Lock()


class _PageLimitExceeded(Exception):
    """仅在排版内部传递页数边界，不能把业务异常直接抛进 ReportLab 回调。

    ReportLab 会用新文本重新构造回调异常；WorkspaceError 需要三个参数，
    直接抛出会被重包装成 TypeError。采用普通异常并在排版外映射稳定错误码。
    """


def render_meeting_pdf(document: dict[str, Any]) -> bytes:
    """兼容既有会议交付端口，保留逐字稿选择及全部字体/体积限制。"""
    return _render_pdf(document, report=False)


def render_report_pdf(document: dict[str, Any]) -> bytes:
    """报告沿用同一字体、纯文本转义和有界排版器，不伪造会议或添加行动项。"""
    return _render_pdf(document, report=True)


def _render_pdf(document: dict[str, Any], *, report: bool) -> bytes:
    """有界串行渲染防止字体注册竞态；锁不涉及数据库事务或私人持久缓存。

    本函数不保存源材料或 PDF 临时文件。调用方必须在事务外渲染，之后再认证、
    重验所见版本/内容摘要；失效时销毁内存输出，不交付旧副本。
    """
    require(
        len(json.dumps(document, ensure_ascii=False).encode("utf-8")) <= 256 * 1024,
        422,
        "pdf_too_large",
        "内容过大，请使用文本导出",
    )
    with _RENDER_LOCK:
        for weight in (400, 600):
            name = f"QxbPDF{weight}"
            if name not in pdfmetrics.getRegisteredFontNames():
                try:
                    pdfmetrics.registerFont(TTFont(name, str(FONT_ROOT / f"QxbSans-{weight}.ttf")))
                except (OSError, ValueError, TTFError):
                    raise WorkspaceError(503, "pdf_font_unavailable", "中文导出字体暂不可用") from None
        return _render(document, report=report)


def _render(document: dict[str, Any], *, report: bool = False) -> bytes:
    """严格纯文本排版；字形覆盖与控制字符检查先于 Paragraph XML 解析。"""
    body = ParagraphStyle(
        "body",
        fontName="QxbPDF400",
        fontSize=10.2,
        leading=17,
        wordWrap="CJK",
        spaceAfter=8,
        alignment=TA_LEFT,
        textColor=colors.HexColor("#292A2B"),
    )
    heading = ParagraphStyle(
        "heading",
        parent=body,
        fontName="QxbPDF600",
        fontSize=13,
        leading=20,
        spaceBefore=12,
        spaceAfter=7,
        keepWithNext=True,
    )
    title = ParagraphStyle("title", parent=heading, fontSize=22, leading=31, spaceBefore=8, spaceAfter=13)
    small = ParagraphStyle(
        "small", parent=body, fontSize=8.5, leading=14, textColor=colors.HexColor("#666666")
    )
    story: list[Any] = []

    def paragraph(value: object, style: ParagraphStyle = body) -> None:
        content = "" if value is None else str(value)
        cmap = pdfmetrics.getFont(style.fontName).face.charToGlyph
        require(
            all(
                (char in "\n\r\t" or ord(char) >= 32) and (char in "\n\r\t" or ord(char) in cmap)
                for char in content
            ),
            422,
            "pdf_unsupported_character",
            "内容含当前字体不支持的字符，请使用文本导出",
        )
        story.append(Paragraph(escape(content).replace("\n", "<br/>").replace("\t", "    "), style))

    label = "报告" if report else "会议纪要"
    paragraph("企小帮 · " + label, small)
    paragraph(document["title"], title)
    if report:
        paragraph(f"报告版本：{document['report_version']}", small)
    if document.get("generated_at"):
        paragraph(f"生成时间：{document['generated_at']}", small)
    paragraph(f"本文件为导出时的{label}副本，请核对 AI 生成内容。", small)
    story.append(Spacer(1, 4 * mm))
    for section in document["sections"]:
        paragraph(section["heading"], heading)
        paragraph(section["body"])
        if section.get("source_ids"):
            paragraph("依据片段：" + "、".join(section["source_ids"]), small)
    if not report:
        paragraph("行动项", heading)
    if not report and not document["action_items"]:
        paragraph("暂无行动项。")
    for index, action in enumerate(document.get("action_items", []), 1):
        paragraph(f"{index}. {action['action']}")
        paragraph(
            f"负责人：{action.get('owner') or '待确认'}    截止日期：{action.get('due_at') or '待确认'}",
            small,
        )
        if action.get("source_ids"):
            paragraph("依据片段：" + "、".join(action["source_ids"]), small)
    if report:
        paragraph("引用版本", heading)
        for source in document["sources"]:
            paragraph(f"{source['source_id']} · {source['label']} · 版本 {source['version']}", small)
            paragraph(f"观察时间：{source['observed_at']}", small)
    if document.get("transcript"):
        paragraph("逐字稿（本人已选择包含）", heading)
        for segment in document["transcript"]:
            start, end = segment["start_ms"] / 1000, segment["end_ms"] / 1000
            paragraph(
                f"[{start:.3f}s - {end:.3f}s] {segment.get('speaker_label') or '说话人未标注'} · {segment['segment_id']}",
                small,
            )
            paragraph(segment["content"])
    stream = BytesIO()
    pdf = SimpleDocTemplate(
        stream,
        pagesize=A4,
        leftMargin=19 * mm,
        rightMargin=19 * mm,
        topMargin=19 * mm,
        bottomMargin=20 * mm,
        title="企小帮" + label,
        author="企小帮",
        subject=label + "导出副本",
        pageCompression=1,
    )

    def page(canvas: Any, _doc: Any) -> None:
        if canvas.getPageNumber() > MAX_PAGES:
            raise _PageLimitExceeded("Meeting page limit exceeded")
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#BEA77E"))
        canvas.setLineWidth(0.6)
        canvas.line(19 * mm, 16 * mm, A4[0] - 19 * mm, 16 * mm)
        canvas.setFillColor(colors.HexColor("#777777"))
        canvas.setFont("QxbPDF400", 8)
        canvas.drawString(19 * mm, 11 * mm, "企小帮 · " + ("报告" if report else "会议") + "副本")
        canvas.drawRightString(A4[0] - 19 * mm, 11 * mm, str(canvas.getPageNumber()))
        canvas.restoreState()

    try:
        pdf.build(story, onFirstPage=page, onLaterPages=page)
    except _PageLimitExceeded:
        # 不交付部分 PDF、不回显排版堆栈或私人正文；保留既有文本导出路径。
        raise WorkspaceError(422, "pdf_too_large", "页数过多，请使用文本导出") from None
    value = stream.getvalue()
    require(len(value) <= MAX_PDF_BYTES, 422, "pdf_too_large", "导出文件过大，请使用文本导出")
    return value
