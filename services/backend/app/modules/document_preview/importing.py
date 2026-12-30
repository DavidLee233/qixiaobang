"""显式确认入库用例：授权→源重解析→指纹核对→知识与来源账据原子写入。

仅CPU本地解析（PDF使用独立受限进程），无云服务、预算或模型调用。沿用个人→公司知识→商务账户
锁序，同一文件ready不可覆盖；删除使用数据库触发器同事务清除派生正文。
客户端只提交确认元数据，不能夹带正文、定位、作者或租户。
"""

import hashlib
import json
from typing import Any, Protocol
from app.modules.knowledge.application import Knowledge
from app.modules.knowledge.domain import KnowledgeError, require, validate_material
from app.providers.adapters.document_parser import parse_bytes
from app.providers.adapters.local_ocr import OCR_VERSION, parse_ocr
from .application import Source, preview


class ImportStore(Protocol):
    """来源账据端口；只返回映射且不提交，知识正文由原知识库端口管理。"""

    def find(self, file_id: str, scope: str) -> dict[str, Any] | None: ...
    def add(self, values: dict[str, Any]) -> None: ...


class DocumentImports:
    def __init__(self, knowledge: Knowledge, source: Source, store: ImportStore):
        self.knowledge, self.source, self.store = knowledge, source, store

    def confirm(
        self,
        file_id: str,
        source_version: int,
        parser_version: str,
        preview_fingerprint: str,
        title: str,
        scope: str,
        confirmed: bool,
    ) -> dict[str, Any]:
        """整个操作参与请求事务；失败回滚版本/块/账据，不保存半成品。

        同文件/范围内容相同的重试只返回原始活动版本；被修订、停用或删除后
        返回冲突，不能因网络重试复活材料。不同范围必须另一次明确确认。
        """
        require(confirmed is True, 422, "confirmation_required", "请先核对解析内容与入库范围")
        require(scope in {"private", "company"}, 422, "invalid_scope", "请选择入库范围")
        self.knowledge.writable(scope)
        # OCR只由已注册解析器版本选择，不能让客户端正文或任意模式替代原件。
        # 重新逐页识别后再核对指纹，失败无写入；默认文字解析规则保持兼容。
        result = preview(
            self.source,
            file_id,
            parse_ocr if parser_version == OCR_VERSION else parse_bytes,
            selected_version=OCR_VERSION if parser_version == OCR_VERSION else None,
        )
        return self.commit_verified(
            result, file_id, source_version, parser_version, preview_fingerprint, title, scope, confirmed
        )

    def commit_verified(
        self,
        result: dict[str, Any],
        file_id: str,
        source_version: int,
        parser_version: str,
        preview_fingerprint: str,
        title: str,
        scope: str,
        confirmed: bool,
    ) -> dict[str, Any]:
        """仅供已验源且按序加锁的内部调用。结果来自同步重算或完整的长任务检查点。

        本方法不提交事务。两种方式共享同一来源唯一键、定位、编辑冲突和删源规则。
        """
        require(confirmed is True, 422, "confirmation_required", "请先核对入库范围")
        require(scope in {"private", "company"}, 422, "invalid_scope", "请选择入库范围")
        require(
            file_id == result["file_id"]
            and type(source_version) is int
            and source_version == result["source_version"]
            and parser_version == result["parser_version"]
            and preview_fingerprint == result["preview_fingerprint"],
            409,
            "document_preview_changed",
            "预览版本已变化，请重新预览并确认",
        )
        blocks = result["blocks"]
        require(
            bool(blocks) and len(blocks) <= 2048,
            422,
            "document_import_limit",
            "没有可入库文字或段落超过2048条，请拆分文件后重试",
        )
        content = "\n".join(block["content"] for block in blocks)
        # UTF-8字节上限与知识分块上限不能被解析器的字符上限替代；不截断入库。
        validate_material(title, content, "txt", scope)
        digest = hashlib.sha256(
            json.dumps(
                [file_id, source_version, parser_version, preview_fingerprint, title, scope],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        old = self.store.find(file_id, scope)
        if old is not None:
            require(
                old["request_fingerprint"] == digest,
                409,
                "document_already_imported",
                "该文件已入库，请在知识库中查看或编辑原材料",
            )
            try:
                document = self.knowledge.get(old["document_id"])
            except KnowledgeError:
                raise KnowledgeError(
                    409, "document_already_imported", "原入库材料已删除，不会自动重建"
                ) from None
            require(
                document["version"] == 1 and document["status"] == "active",
                409,
                "document_already_imported",
                "原入库材料已变更，请到知识库核对",
            )
            return document
        document = self.knowledge.create(title, content, "txt", scope, True)
        offset, locators = 0, []
        for block in blocks:
            end = offset + len(block["content"])
            locators.append({"locator": block["locator"], "start": offset, "end": end})
            offset = end + 1
        self.store.add(
            {
                "document_id": document["id"],
                "target_owner_id": document["owner_id"],
                "file_id": file_id,
                "scope": scope,
                "source_version": source_version,
                "parser_version": parser_version,
                "preview_fingerprint": preview_fingerprint,
                "request_fingerprint": digest,
                "locators": locators,
            }
        )
        return document
