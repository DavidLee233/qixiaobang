"""从指定上游 wheel 制备仅供企小帮内部安装的 headless OCR 构件。

不执行上游代码、不联网、不修改已安装环境。上游对 GUI OpenCV 的依赖与服务端
唯一的 cv2 提供者冲突。仅改该依赖和本地版本，保留模型、许可和 Python 源文件；
重新生成 RECORD 后交给 pip 正常解析，不能用 --no-deps 掩盖后续依赖缺失。
"""

import argparse
from base64 import urlsafe_b64encode
import csv
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ORIGIN = "rapidocr_onnxruntime-1.4.4"
LOCAL = ORIGIN + "+qxb.1"
SUFFIX = "-py3-none-any.whl"
EXPECTED = "971d7d5f223a7a808662229df1ef69893809d8457d834e6373d3854bc1782cbf"


def build(directory: Path) -> Path:
    """整包先验真再解压，避免校验与读取之间替换源文件。只向目标目录写新包。"""
    raw = (directory / (ORIGIN + SUFFIX)).read_bytes()
    if sha256(raw).hexdigest() != EXPECTED:
        raise ValueError("RapidOCR 上游 wheel 摘要不匹配")
    target = directory / (LOCAL + SUFFIX)
    prefix = LOCAL + ".dist-info/"
    rows = StringIO(newline="")
    writer = csv.writer(rows, lineterminator="\n")
    output = BytesIO()
    with ZipFile(BytesIO(raw)) as source, ZipFile(output, "w") as result:
        for name in source.namelist():
            path = name.replace(ORIGIN + ".dist-info/", prefix, 1)
            if path == prefix + "RECORD":
                continue
            content = source.read(name)
            if path == prefix + "METADATA":
                for old, new in (
                    (b"Version: 1.4.4", b"Version: 1.4.4+qxb.1"),
                    (
                        b"Requires-Dist: opencv-python>=4.5.1.48",
                        b"Requires-Dist: opencv-python-headless==5.1.0.95",
                    ),
                ):
                    if content.count(old) != 1:
                        raise ValueError("RapidOCR 元数据与锁定版本不一致")
                    content = content.replace(old, new)
            result.writestr(ZipInfo(path), content, compress_type=ZIP_DEFLATED)
            digest = urlsafe_b64encode(sha256(content).digest()).rstrip(b"=").decode("ascii")
            writer.writerow((path, "sha256=" + digest, len(content)))
        writer.writerow((prefix + "RECORD", "", ""))
        result.writestr(ZipInfo(prefix + "RECORD"), rows.getvalue().encode("utf-8"))
    target.write_bytes(output.getvalue())
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(build(parser.parse_args().directory))
