"""候选来源标识的纯编码契约；复用旧 36 字符列，不新增表或伪造消息。

普通消息仍使用标准带连字符 UUID。会议使用 mtg: 加 32 位 UUID 十六进制，
恰好 36 字符且与消息空间不重合；数据库原唯一键继续约束本人同来源版本。
这里只编解码标识，不把一个合法 UUID 当作来源存在、所有权或授权证明。
"""

from uuid import UUID


def meeting_key(identifier: str) -> str:
    return "mtg:" + UUID(identifier).hex


def meeting_id(key: str) -> str | None:
    if not key.startswith("mtg:") or len(key) != 36:
        return None
    try:
        identifier = UUID(key[4:])
    except ValueError:
        return None
    return str(identifier) if key == "mtg:" + identifier.hex else None
