"""把扩展凭据与部署目录中的完整收件人绑定，防止不同草稿或发布行串用。

内置服务继续使用旧版 Fernet 密文。扩展服务的标记在密文内外各一份：
外层阻止旧路径直接解密，内层校验目录摘要。即使误删外层，内层的换行也
不可能作为合法 HTTP 凭据通过；不在异常、审计或响应中输出明文及密文。
"""

from app.modules.model_admin.vault import VaultUnavailable, reveal, seal
from .schemas import Provider

_PREFIX = "recipient-v1:"


def protect(key: str, provider: Provider | None) -> str:
    """调用方已校验 Key 只含可见 ASCII；仅保存草稿时加密，发布只复制密文。"""
    if provider is None:
        return seal(key)
    return _PREFIX + seal(provider.stamp + "\n" + key)


def open_key(encrypted: str, provider: Provider | None) -> str:
    """在发布和装配客户端时复核收件人；解密失败绝不改用部署挂载。"""
    if encrypted.startswith(_PREFIX) != (provider is not None):
        raise VaultUnavailable
    value = reveal(encrypted.removeprefix(_PREFIX))
    if provider is not None:
        stamp, separator, value = value.partition("\n")
        if not separator or stamp != provider.stamp:
            raise VaultUnavailable
    if not 1 <= len(value) <= 4096 or not all(33 <= ord(c) <= 126 for c in value):
        raise VaultUnavailable
    return value
