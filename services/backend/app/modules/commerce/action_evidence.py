"""行动附件的文件端口。只绑定已上传的本人文档，绝不为派发人切换数据库身份。

跨所有者下载必须先由行动用例检查当前参与资格。PostgreSQL 再通过受限函数按
行动和提交版本核实授权，普通 /files 列表、下载和删除仍只能访问自己的文件。
"""

from dataclasses import dataclass
from hashlib import sha256
import unicodedata

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core import Principal
from .domain import CommerceError
from .models import PrivateFile, Chunk
from .storage import FileStore

_LIMIT = 10 * 1024 * 1024


@dataclass(frozen=True)
class ProofData:
    name: str
    content: bytes
    digest: str


def _load(tenant: str, owner: str, name: str, size: int, keys: list[str]) -> ProofData | None:
    """在返回任何字节之前验证整份内容，防止损坏分片被当作新的合法凭证。"""
    if not 0 < size <= _LIMIT or not 1 <= len(keys) <= 10:
        return None
    if not name.strip() or any(c in "/\\" or unicodedata.category(c) in {"Cc", "Cf"} for c in name):
        return None
    try:
        store = FileStore(tenant, owner)
        content = b"".join(store.read(key) for key in keys)
    except (CommerceError, OSError):
        return None
    if len(content) != size:
        return None
    return ProofData(name, content, sha256(content).hexdigest())


def _document(session: Session, tenant: str, owner: str, identifier: str) -> ProofData | None:
    # 锁定不可变文件直至此次提交结束，避免删除状态与新授权交错；从不新增容量占用。
    row = session.execute(
        select(PrivateFile.name, PrivateFile.size_bytes)
        .where(
            PrivateFile.tenant_id == tenant,
            PrivateFile.owner_id == owner,
            PrivateFile.id == identifier,
            PrivateFile.state == "ready",
            PrivateFile.purpose == "document",
            PrivateFile.received_bytes == PrivateFile.size_bytes,
            PrivateFile.size_bytes <= _LIMIT,
        )
        .with_for_update(read=True)
    ).first()
    if not row:
        return None
    chunks = session.execute(
        select(Chunk.index, Chunk.storage_key)
        .where(Chunk.file_id == identifier, Chunk.tenant_id == tenant, Chunk.owner_id == owner)
        .order_by(Chunk.index)
        .limit(11)
    ).all()
    if any(part[0] != i for i, part in enumerate(chunks)):
        return None
    return _load(tenant, owner, row[0], row[1], [part[1] for part in chunks])


def bind_document(session: Session, actor: Principal, identifier: str) -> ProofData | None:
    """仅允许本人主动提交，失败统一隐藏文件是否存在或归他人所有。"""
    return _document(session, actor.tenant_id, actor.user_id, identifier)


def read_proof(
    session: Session, actor: Principal, action_id: str, version: int, owner: str, file_id: str
) -> ProofData | None:
    """只接受来自行动权限仓库的绑定。生产库只用行动和版本查清单，不接收外部文件定位。"""
    if session.get_bind().dialect.name == "postgresql":
        rows = session.execute(
            text("SELECT * FROM public.qxb_action_proof(:aid,:v) ORDER BY part"),
            {"aid": action_id, "v": version},
        ).all()
        if not rows or any(r[0] != i or r[1] != owner or r[2] != file_id for i, r in enumerate(rows)):
            return None
        return _load(actor.tenant_id, owner, rows[0][3], rows[0][4], [r[5] for r in rows])
    # SQLite 合成环境没有安全定义者函数；调用者提供的绑定来自已授权的、不可改写的凭证行。
    return _document(session, actor.tenant_id, owner, file_id)
