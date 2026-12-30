"""有界预览用例；只读受权来源，解析失败不持久化部分正文或标记文件解析成功。"""

import hashlib
import json
from typing import Any, Protocol
from collections.abc import Callable
from app.providers.common import ObjectRef
from app.providers.adapters.document_parser import parser_version


class Source(Protocol):
    def read(self, file_id: str) -> tuple[ObjectRef, bytes]: ...


class Block(Protocol):
    @property
    def locator(self) -> str: ...
    @property
    def content(self) -> str: ...


def preview(
    source: Source,
    file_id: str,
    parser: Callable[[bytes, str], tuple[Block, ...]],
    *,
    selected_version: str | None = None,
) -> dict[str, Any]:
    """权限与数据读取由来源端口保证；本地CPU解析，无凭据或外部服务调用。

    结果只供用户核对，不存为引用或检索索引；独立确认入口重新读取并绑定
    来源版本及删除传播。单次预览不会自动消费帮豆或改文件ready状态。
    """
    ref, data = source.read(file_id)
    blocks = parser(data, ref.media_type)
    return assemble(
        str(ref.object_id),
        ref.version,
        selected_version or parser_version(ref.media_type),
        [{"locator": block.locator, "content": block.content} for block in blocks],
    )


def assemble(file_id: str, version: int, parser: str, rows: list[dict[str, str]]) -> dict[str, Any]:
    """两条路径复用完整结果的规范化指纹。仅接收服务端解析或校验后的完整块。"""
    result = {
        "file_id": file_id,
        "source_version": version,
        "parser_version": parser,
        "persisted": False,
        "blocks": rows,
    }
    # 指纹绑定原文件、不可变版本、解析器及完整有序段落；客户端不能用任意
    # 正文替代预览。同步确认重解析，长任务重验原件及有时限的服务端检查点。
    result["preview_fingerprint"] = hashlib.sha256(
        json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return result
