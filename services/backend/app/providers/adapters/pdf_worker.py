"""独立PDF CPU工作进程：无应用导入、无继承凭据、无磁盘材料或联网回退。

必须先成功设置OS硬资源限制，再读stdin及导入解析库；平台不支持即拒绝。
只输出有界UTF-8 JSON或固定错误码，日志、异常、文件元数据不进入父进程。
Linux生产使用RLIMIT；Windows开发/测试使用进程Job内存限制与父进程超时。
"""

from io import BytesIO
import json
import logging
import os
import sys
from typing import Any

_MAX_INPUT = 10 * 1024 * 1024
_MEMORY = 384 * 1024 * 1024
_MAX_TEXT = 200 * 1024
_JOB: Any = None


def _limits(memory: int = _MEMORY, cpu_seconds: int = 8) -> None:
    """硬限额失败不能降级为主进程解析；不调整宿主或其它进程资源配置。"""
    global _JOB
    if os.name == "posix":
        import importlib

        # Windows类型检查器不暴露resource常量，动态装载仅发生在POSIX分支；
        # 此处失败仍闭锁，Linux隔离探针另核对实际硬限额而非忽略平台差异。
        resource = importlib.import_module("resource")

        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        return
    if os.name != "nt":
        raise RuntimeError("unsupported limits")
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")
        ]

    class Basic(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong),
            ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD),
            ("minimum", ctypes.c_size_t),
            ("maximum", ctypes.c_size_t),
            ("active", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("basic", Basic),
            ("io", Counters),
            ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t),
            ("peak_process", ctypes.c_size_t),
            ("peak_job", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise RuntimeError("job unavailable")
    info = Extended()
    # 限一进程、单进程384MiB，句柄随本进程退出关闭；不授予任何子进程额度。
    info.basic.flags = 0x00000008 | 0x00000100 | 0x00002000
    info.basic.active = 1
    info.process_memory = memory
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise RuntimeError("job limit unavailable")
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        raise RuntimeError("job assignment unavailable")
    _JOB = job


class Rejected(Exception):
    """仅在本进程内传固定原因，不携带解析库原始异常。"""


def _parse(data: bytes) -> dict[str, Any]:
    """只提取PDF现有文本层；不OCR、不恢复坏交叉表、不读取脚本/表单/附件。

    PDF阅读顺序不是版面/表格保真；以实体页及抽取的非空文本行定位。任一页
    没文字即整份拒绝，避免将扫描页静默省略后冒充完整结果让用户确认。
    """
    import pypdf

    if pypdf.__version__ != "7.4.2":
        raise Rejected("pdf_runtime_unavailable")
    # 将解压、解析对象与页树工作量降到本产品限额；OS硬上限覆盖累计缓存。
    with pypdf.apply_configuration(
        maximum_declared_stream_length=4 * 1024 * 1024,
        array_based_stream_maximum_output_length=4 * 1024 * 1024,
        zlib_maximum_output_length=4 * 1024 * 1024,
        lzw_maximum_output_length=4 * 1024 * 1024,
        run_length_maximum_output_length=4 * 1024 * 1024,
        ascii85_maximum_output_length=4 * 1024 * 1024,
        stream_decoding_work_maximum_length=8 * 1024 * 1024,
        stream_parsing_work_maximum_count=100000,
        array_maximum_element_count=10000,
        dictionary_maximum_element_count=10000,
        page_tree_maximum_entries=1000,
        page_tree_maximum_depth=30,
        page_tree_maximum_page_entries=20000,
        xform_maximum_invocations_per_extraction=100,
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
            raise Rejected("pdf_password_protected")
        count = len(reader.pages)
        if not 1 <= count <= 80:
            raise Rejected("pdf_limit_exceeded")
        blocks: list[dict[str, str]] = []
        total = 0
        for page_number, page in enumerate(reader.pages, 1):
            text = page.extract_text()
            if not text or not text.strip():
                raise Rejected("pdf_page_without_text")
            paragraph = 0
            for line in text.splitlines():
                if not line.strip():
                    continue
                if "\ufffd" in line or any(
                    (ord(char) < 32 and char != "\t") or ord(char) == 127 for char in line
                ):
                    raise Rejected("pdf_invalid")
                total += len(line.encode("utf-8", errors="strict")) + (1 if blocks else 0)
                paragraph += 1
                if total > _MAX_TEXT or len(blocks) >= 2048:
                    raise Rejected("pdf_limit_exceeded")
                blocks.append({"locator": f"page:{page_number};paragraph:{paragraph}", "content": line})
        return {"parser_version": "local-pdf-pypdf-7.4.2-v1", "pages": count, "blocks": blocks}


def main() -> None:
    logging.disable(logging.CRITICAL)
    try:
        _limits()
    except Exception:
        response: dict[str, Any] = {"error": "pdf_runtime_unavailable"}
    else:
        try:
            data = sys.stdin.buffer.read(_MAX_INPUT + 1)
            if not 0 < len(data) <= _MAX_INPUT:
                raise Rejected("pdf_limit_exceeded")
            response = _parse(data)
        except Rejected as error:
            response = {"error": str(error)}
        except (ImportError, ModuleNotFoundError):
            response = {"error": "pdf_runtime_unavailable"}
        except Exception:
            # 包含无效文件、字体解码、资源上限/递归错误，不输出部分正文或堆栈。
            response = {"error": "pdf_invalid"}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


if __name__ == "__main__":
    main()
