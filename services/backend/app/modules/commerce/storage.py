"""专属私有卷中的不可变分片；目录不暴露静态服务。

写入使用随机键与原子 rename，读取验证路径边界。数据库失败可留下不可见孤儿，
维护命令在账户锁内回收；引用中的对象仅在已提交删除意图后删除，可安全重试。
"""

import os
from pathlib import Path
from uuid import uuid4
import hashlib

from .domain import CommerceError


class FileStore:
    def __init__(self, tenant_id: str, owner_id: str):
        root = os.getenv("QXB_FILE_ROOT")
        if not root:
            raise CommerceError("STORAGE_UNCONFIGURED", 503)
        self.root = Path(root).resolve()
        self.directory = self.root / hashlib.sha256((tenant_id + ":" + owner_id).encode()).hexdigest()
        if self.directory.resolve() != self.directory:
            raise CommerceError("INVALID_STORAGE_KEY", 500)

    def path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if path.parent != self.directory or path.is_symlink():
            raise CommerceError("INVALID_STORAGE_KEY", 500)
        return path

    def write(self, content: bytes) -> str:
        if not content or len(content) > 1024 * 1024:
            raise CommerceError("INVALID_CHUNK", 422)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / str(uuid4())
        temporary = path.with_suffix(".part")
        with temporary.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
        return path.relative_to(self.root).as_posix()

    def read(self, key: str) -> bytes:
        try:
            with self.path(key).open("rb") as handle:
                content = handle.read(1024 * 1024 + 1)
            if len(content) > 1024 * 1024:
                raise CommerceError("STORAGE_CORRUPT", 503)
            return content
        except OSError as error:
            raise CommerceError("STORAGE_UNAVAILABLE", 503) from error

    def remove(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)
