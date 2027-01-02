"""扫描PDF本地CPU识别工作进程；仅处理管道字节，绝不下载/外发/执行PDF动作。

在加载任何原生渲染库或模型前设置OS硬限制；原件、位图和文字只在内存中。
模型和主要运行库锁定版本与SHA-256，识别全部页后一次输出，失败无部分正文。
此资源护栏不构成任意恶意原生代码的安全沙箱，生产运行仍沿用非root容器。
"""

from io import BytesIO
import base64
from contextlib import closing
import hashlib
import importlib.metadata
import json
import logging
import math
from pathlib import Path
import runpy
import sys
from typing import Any

VERSION = "local-pdf-ocr-ppocr-v1"
MAX_PAGES = 4
LONG_VERSION = "local-pdf-ocr-ppocr-async-v1"
MAX_LONG_PAGES = 32
MAX_LONG_PIXELS = 192_000_000
MAX_PIXELS = 8_000_000
MAX_TOTAL_PIXELS = 24_000_000
MAX_TEXT = 200 * 1024
MODELS = {
    "ch_PP-OCRv4_det_infer.onnx": "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9",
    "ch_PP-OCRv4_rec_infer.onnx": "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b",
    "ch_ppocr_mobile_v2.0_cls_infer.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
}
PACKAGES = {
    "rapidocr-onnxruntime": "1.4.4",
    "pypdfium2": "5.16.0",
    "pypdf": "7.4.2",
    "onnxruntime": "1.32.0",
    "numpy": "2.5.5",
    "opencv-python-headless": "5.1.0.95",
}


class Rejected(Exception):
    """只携带固定业务原因；底层异常不经stdout回传。"""


def _engine() -> Any:
    """只加载随锁定wheel安装的三个模型，缺失/变更失败即拒绝，不下载替代物。"""
    distribution = importlib.metadata.distribution("rapidocr-onnxruntime")
    directory = Path(str(distribution.locate_file("rapidocr_onnxruntime/models"))).resolve()
    configuration = directory.parent / "config.yaml"
    if (
        not configuration.is_file()
        or hashlib.sha256(configuration.read_bytes()).hexdigest()
        != "bf94a1da4cba828e67b1d61e27cee14d9e7da27c9f272e04048a17e41ae97332"
    ):
        raise Rejected("ocr_runtime_unavailable")
    for name, expected in MODELS.items():
        asset = directory / name
        if not asset.is_file() or asset.stat().st_size > 16 * 1024 * 1024:
            raise Rejected("ocr_runtime_unavailable")
        if hashlib.sha256(asset.read_bytes()).hexdigest() != expected:
            raise Rejected("ocr_runtime_unavailable")
    from rapidocr_onnxruntime import RapidOCR
    import cv2

    cv2.setNumThreads(1)
    return RapidOCR(
        det_model_path=str(directory / "ch_PP-OCRv4_det_infer.onnx"),
        cls_model_path=str(directory / "ch_ppocr_mobile_v2.0_cls_infer.onnx"),
        rec_model_path=str(directory / "ch_PP-OCRv4_rec_infer.onnx"),
        intra_op_num_threads=1,
        inter_op_num_threads=1,
        det_intra_op_num_threads=1,
        det_inter_op_num_threads=1,
        cls_intra_op_num_threads=1,
        cls_inter_op_num_threads=1,
        rec_intra_op_num_threads=1,
        rec_inter_op_num_threads=1,
        det_use_cuda=False,
        cls_use_cuda=False,
        rec_use_cuda=False,
        det_use_dml=False,
        cls_use_dml=False,
        rec_use_dml=False,
        det_limit_side_len=1600,
        det_limit_type="max",
        max_side_len=4096,
        text_score=0.0,
        print_verbose=False,
    )


def _lines(rows: Any) -> list[str]:
    """逐个检查引擎输出，不静默过滤低分文字后冒充完整结果。

    置信度门槛不是识别正确率证明；已通过的结果也必须人工对照原件审阅。
    保留引擎阅读序，以实体页/提取段定位，不宣称恢复表格或语义自然段。
    """
    if not isinstance(rows, list) or not rows:
        raise Rejected("ocr_no_text")
    if len(rows) > 2048:
        raise Rejected("ocr_limit_exceeded")
    lines = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise Rejected("ocr_invalid")
        _box, text, score = row
        if not isinstance(text, str) or not text.strip():
            raise Rejected("ocr_invalid")
        if not isinstance(score, (int, float)) or isinstance(score, bool) or not math.isfinite(score):
            raise Rejected("ocr_invalid")
        if not 0 <= score <= 1:
            raise Rejected("ocr_invalid")
        if score < 0.8:
            raise Rejected("ocr_low_confidence")
        if "\ufffd" in text or any(ord(char) < 32 or ord(char) == 127 for char in text):
            raise Rejected("ocr_invalid")
        text.encode("utf-8", errors="strict")
        lines.append(text.strip())
    return lines


def _parse(data: bytes, requested: int | None = None, *, render_only: bool = False) -> dict[str, Any]:
    """所有页均渲染为图像识别，避免带标题文本层的扫描页被误当成已完整提取。

    加密/坏页/无文字/低置信度整份拒绝；不合并旧文本层，不执行表单、链接、
    JavaScript、附件或页面动作。页像素计量在渲染前，位图逐页关闭，不累积。
    """
    # 原生库首次处理不可信字节前核对版本；不在解析之后才发现组件不符。
    for name, expected in PACKAGES.items():
        # 旧离线镜像保留原版本；新镜像仅将同一个 wheel 的 OpenCV 依赖改为 headless。
        # 不接受任意本地版本，模型与配置仍须逐一通过下方的完整性检查。
        installed = importlib.metadata.version(name)
        if name == "rapidocr-onnxruntime" and installed == "1.4.4+qxb.1":
            continue
        if installed != expected:
            raise Rejected("ocr_runtime_unavailable")
    import pypdf
    import pypdfium2 as pdfium

    with pypdf.apply_configuration(
        maximum_declared_stream_length=4 * 1024 * 1024,
        page_tree_maximum_entries=100,
        page_tree_maximum_depth=15,
        page_tree_maximum_page_entries=500,
        jbig2dec_binary=None,
    ):
        reader = pypdf.PdfReader(
            BytesIO(data),
            strict=True,
            root_object_recovery_limit=0,
            xref_stream_maximum_entries=100000,
            xref_rebuild_maximum_entries=100000,
        )
        if reader.is_encrypted:
            raise Rejected("ocr_invalid")
        count = len(reader.pages)
        if not 1 <= count <= (MAX_PAGES if requested is None else MAX_LONG_PAGES):
            raise Rejected("ocr_limit_exceeded")
        if requested is not None and (type(requested) is not int or not 1 <= requested <= count):
            raise Rejected("ocr_invalid")
    blocks: list[dict[str, str]] = []
    total_pixels, total_text = 0, 0
    with pdfium.PdfDocument(data) as document:
        if len(document) != count:
            raise Rejected("ocr_invalid")
        # 尺寸预检完整文件后才加载模型/渲染。两次访问都在同一内存不可变原件中。
        for index in range(count):
            with closing(document[index]) as page:
                width, height = page.get_size()
                if not all(math.isfinite(v) and 0 < v <= 2048 for v in (width, height)):
                    raise Rejected("ocr_limit_exceeded")
                pixels = math.ceil(width * 2) * math.ceil(height * 2)
                total_pixels += pixels
                if pixels > MAX_PIXELS or total_pixels > (
                    MAX_TOTAL_PIXELS if requested is None else MAX_LONG_PIXELS
                ):
                    raise Rejected("ocr_limit_exceeded")
        # 外部路径仅复用受限渲染，不加载本地识别模型。子进程没有任何服务
        # 凭据，也不能决定发送给谁；返回的 PNG 由像素重新编码，不含 PDF 元数据。
        engine = None if render_only else _engine()
        # 长任务只渲染被领取的实体页，保留真实页码。每次仍须核对原件总页数和
        # 全部页面尺寸，避免把只通过了首段校验的超限文档分批识别。
        for index in range(count) if requested is None else (requested - 1,):
            with closing(document[index]) as page:
                # 禁止表单渲染初始化；固定144dpi，BGR numpy内存视图只活到关闭位图。
                bitmap = page.render(scale=2, may_draw_forms=False, rev_byteorder=False)
                try:
                    if render_only:
                        import cv2

                        cv2.setNumThreads(1)
                        ok, image = cv2.imencode(".png", bitmap.to_numpy())
                        if not ok or image.nbytes > 8 * 1024 * 1024:
                            raise Rejected("ocr_limit_exceeded")
                        return {
                            "page": requested,
                            "pages": count,
                            "png": base64.b64encode(image).decode("ascii"),
                        }
                    if engine is None:
                        raise Rejected("ocr_runtime_unavailable")
                    rows, _timings = engine(bitmap.to_numpy(), text_score=0.0)
                    for paragraph, text in enumerate(_lines(rows), 1):
                        total_text += len(text.encode("utf-8")) + (1 if blocks else 0)
                        if len(blocks) >= 2048 or total_text > MAX_TEXT:
                            raise Rejected("ocr_limit_exceeded")
                        blocks.append({"locator": f"page:{index + 1};paragraph:{paragraph}", "content": text})
                finally:
                    bitmap.close()
    return {
        "parser_version": VERSION if requested is None else LONG_VERSION,
        "pages": count,
        "blocks": blocks,
    }


def main() -> None:
    """资源限制必须先成功；异常仅返回固定码，stdout禁止库日志和部分正文。"""
    logging.disable(logging.CRITICAL)
    try:
        limits = runpy.run_path(str(Path(__file__).with_name("pdf_worker.py")))["_limits"]
        limits(memory=2 * 1024 * 1024 * 1024, cpu_seconds=20)
    except Exception:
        response: dict[str, Any] = {"error": "ocr_runtime_unavailable"}
    else:
        try:
            data = sys.stdin.buffer.read(10 * 1024 * 1024 + 1)
            if not 0 < len(data) <= 10 * 1024 * 1024:
                raise Rejected("ocr_limit_exceeded")
            if len(sys.argv) == 1:
                response = _parse(data)
            elif (
                len(sys.argv) == 3
                and sys.argv[1] in ("--page", "--render")
                and sys.argv[2].isascii()
                and sys.argv[2].isdecimal()
            ):
                response = _parse(data, int(sys.argv[2]), render_only=sys.argv[1] == "--render")
            else:
                raise Rejected("ocr_invalid")
        except Rejected as error:
            response = {"error": str(error)}
        except (ImportError, ModuleNotFoundError, importlib.metadata.PackageNotFoundError, OSError):
            response = {"error": "ocr_runtime_unavailable"}
        except Exception:
            response = {"error": "ocr_invalid"}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


if __name__ == "__main__":
    main()
