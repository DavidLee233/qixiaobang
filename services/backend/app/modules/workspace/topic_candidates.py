"""私有关注意图：只保留明确请求，不回扫历史，不授权扫描或外发。

沿用 WatchTopic 的租户、所有者和版本边界。写操作只在调用者持有本人作用域
锁的事务内执行；待审及忽略状态永远不进入执行器的 active 集合。
"""

import hashlib
import re
import unicodedata
from typing import Any

from .ports import Store

Row = dict[str, Any]
FORMAL = {"active", "disabled"}


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _digest(text: str) -> str:
    return hashlib.sha256(normalize(text).casefold().encode()).hexdigest()


def extract(content: str) -> str | None:
    """只接受单句指令。宁可漏掉模糊表述，也不把提问、网址或凭据当成关键词。"""
    if len(content) > 160 or "\n" in content.strip():
        return None
    match = re.fullmatch(
        r"(?:请(?:帮我)?|帮我|我要|我想)(?:持续|重点|长期)?关注\s*([\w \-·]{2,80})[。.!]?",
        normalize(content),
    )
    if not match:
        return None
    text = match[1].strip()
    if len(text) < 2 or re.search(
        r"\d{7}|验证码|密码|密钥|令牌|token|api[ _-]?key|如果|假设|是否|[吗么呢]$", text, re.I
    ):
        return None
    return text


def collect(store: Store, message_id: str) -> None:
    """仅在新用户消息保存时触发。相同关注、已停用及本人忽略过的词都不再提示。"""
    message = store.get("Message", message_id)
    if message["status"] != "active" or message["data"].get("role") != "user":
        return
    text = extract(message["data"]["content"])
    if not text:
        return
    digest = _digest(text)
    for row in store.rows("WatchTopic"):
        if row["status"] == "dismissed" and row["data"].get("digest") == digest:
            return
        if row["status"] in FORMAL | {"candidate"} and _digest(row["data"]["text"]) == digest:
            return
    store.add(
        "WatchTopic",
        {"text": text, "source_id": message["conversation_id"], "message_id": message_id},
        "candidate",
    )


def source_title(store: Store, row: Row) -> str | None:
    """列表和确认均重新检查本人活动来源，不能仅凭旧页面中的标题、正文或版本批准。"""
    data = row["data"]
    chats = store.rows("Conversation", id=data["source_id"], status="active")
    messages = store.rows(
        "Message", id=data["message_id"], conversation_id=data["source_id"], status="active"
    )
    if not chats or not messages:
        return None
    body = messages[0]["data"]
    if body.get("role") != "user" or extract(body["content"]) != data["text"]:
        return None
    return str(chats[0]["data"]["title"])


def preview(store: Store, pending: list[Row]) -> list[Row]:
    """按最近创建顺序展示 20 项，避免将对话原文、内部去重标识传给客户端。"""
    return [
        {
            "id": row["id"],
            "version": row["version"],
            "source_title": title,
            **{key: row["data"][key] for key in ("text", "source_id", "message_id")},
        }
        for row in reversed(pending[-20:])
        if (title := source_title(store, row)) is not None
    ]


def clear(store: Store, *, source_id: str | None = None, text: str | None = None) -> None:
    """关闭开关清全部待审；删除会话或手工建同名方向仅清匹配项，不碰正式关注。"""
    for row in store.rows("WatchTopic", status="candidate"):
        data = row["data"]
        if source_id is not None and data["source_id"] != source_id:
            continue
        if text is not None and _digest(data["text"]) != _digest(text):
            continue
        store.change("WatchTopic", row["id"], row["version"], {}, "deleted")


def decide(store: Store, row: Row, version: int, accept: bool) -> Row:
    """原行一次性转正或仅保留去重摘要；版本冲突由 Store 拒绝，响应不带摘要。"""
    text = row["data"]["text"]
    data = {"text": text} if accept else {"digest": _digest(text)}
    saved = store.change("WatchTopic", row["id"], version, data, "active" if accept else "dismissed")
    return {key: saved[key] for key in ("id", "version", "status")}
