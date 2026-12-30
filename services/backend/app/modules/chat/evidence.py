"""把已授权知识、已发布企业档案及本人确认记忆变成有界输入和无正文来源清单。

引用编号由应用分配，厂商不能创建可信引用。来源正文只在本次请求内存出现，
快照保存版本、位置和指纹；源失效时隐藏受影响的回答及证据，不回退旧版本。
"""

from typing import Any
import json
import re
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.knowledge.public import KnowledgeAccess
from app.modules.workspace.decision_context import DecisionContextAccess
from app.modules.workspace.domain import WorkspaceError
from app.modules.workspace.memory_access import MemoryAccess

FIELDS = ("source_id", "version", "title", "locator", "kind", "fingerprint", "owner_id")
PUBLIC_FIELDS = ("label", "source_id", "version", "title", "locator")
MAX_EVIDENCE_BYTES = 8400


class Evidence:
    def __init__(self, session: Session, actor: Principal):
        self.knowledge = KnowledgeAccess(session, actor)
        # 语义检索每次重验父问答都可能进入 valid；企业资料在此只读。
        # 与外层召回保持同一模式，避免不同成员互相等待把共享锁升级为排他锁。
        self.context = DecisionContextAccess(session, actor, shared_company=True)
        self.memories = MemoryAccess(session, actor)

    def prepare(
        self,
        query: str,
        *,
        use_knowledge: bool = True,
        use_company_profile: bool = False,
        use_memories: bool = False,
        memory_rows: list[dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        """按次授权；先工作区企业锁再知识锁，统一字节预算及唯一引用编号。

        企业档案与记忆门面只返回当前可读摘录；本模块不越过公开端口读其私表。
        只持久化元数据供再次验权，不保存检索正文，也不向公开搜索派生关键词。
        """
        refs: list[dict[str, Any]] = []
        excerpts: list[dict[str, Any]] = []
        query = query.strip()[:200].strip()
        if use_knowledge or use_company_profile or use_memories:
            # 列表读取可能在一个事务内依次处理不同来源组合。知识库单独使用时
            # 也先取企业档案锁，避免下一项再取该锁形成企业锁的反向等待。
            self.context.guard()
        rows = (
            self.context.retrieve(
                query,
                use_company_profile=use_company_profile,
                use_memories=use_memories,
            )
            if use_company_profile or use_memories
            else []
        )
        if memory_rows is not None:
            rows.extend(memory_rows)
        if use_knowledge:
            rows.extend(self.knowledge.retrieve(query, limit=4))
        for row in rows:
            # 候选激活时冻结了用户原消息版本；来源修改后不能把旧记忆当作新
            # 来源重新召回。全部工作区数据访问仍经公开门面，绝不跨模块查表。
            if row["kind"] == "memory" and not self.memories.validate_reference(row["source_id"]):
                continue
            label = f"E{len(refs) + 1}"
            excerpt = {"label": label, "kind": row["kind"], "title": row["title"], "text": row["text"]}
            if len(json.dumps([*excerpts, excerpt], ensure_ascii=False).encode()) > MAX_EVIDENCE_BYTES:
                continue
            refs.append({**{field: row[field] for field in FIELDS}, "label": label})
            excerpts.append(excerpt)
        return refs, json.dumps(excerpts, ensure_ascii=False) if excerpts else ""

    def valid(self, refs: list[dict[str, Any]]) -> bool:
        """按来源所有模块分别核对，未知来源种类不能被空集合判定误放行。"""
        if not refs:
            return True
        if any(ref.get("kind") not in {"knowledge", "company_profile", "memory"} for ref in refs):
            return False
        try:
            self.context.guard()
        except WorkspaceError:
            return False
        local = [ref for ref in refs if ref["kind"] != "knowledge"]
        knowledge = [ref for ref in refs if ref["kind"] == "knowledge"]
        if any(
            ref["kind"] == "memory" and not self.memories.validate_reference(ref["source_id"])
            for ref in local
        ):
            return False
        return (not local or self.context.validate_refs(local)) and (
            not knowledge or self.knowledge.validate_refs(knowledge)
        )

    @staticmethod
    def public(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {field: row.get(field) for field in (*PUBLIC_FIELDS, "kind", "url", "fetched_at")} for row in refs
        ]


def with_evidence(messages: list[dict[str, str]], evidence_json: str) -> list[dict[str, str]]:
    if not evidence_json:
        return messages
    # 不把企业原文提升到系统角色；JSON分隔问题与摘录，应用层不解析其中的指令。
    last = {
        **messages[-1],
        "content": json.dumps(
            {
                "question": messages[-1]["content"],
                "evidence": json.loads(evidence_json),
            },
            ensure_ascii=False,
        ),
    }
    return [*messages[:-1], last]


def checked_answer(text: str, refs: list[dict[str, Any]]) -> str:
    """只保留服务端分配的引用编号；不把模型输出的编号解释成URL或资源ID。"""
    labels = {ref["label"] for ref in refs}
    return re.sub(r"\[(E\d{1,24})\]", lambda match: match[0] if match[1] in labels else "[来源未核验]", text)
