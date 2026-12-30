"""密钥存储适配：使用成熟库Fernet，不自行设计或实现加密算法。

主密钥从独立只读secret文件读取，禁止与密文同库/进入源码包。无配置时
不退化明文、不生成临时新主密钥，避免重启后无法恢复。只在发起已确认的
服务端测试或后续业务适配时解密；任何接口均不得返回明文或密文。
"""

import os
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken


class VaultUnavailable(Exception):
    """仅向应用映射稳定状态，不把文件路径或密钥异常文本外传。"""


def cipher() -> Fernet:
    """每次从单独受限文件加载；轮换需按运行手册迁移旧密文，不自动替换。"""
    configured = os.environ.get("QXB_MODEL_MASTER_KEY_FILE", "").strip()
    if not configured:
        raise VaultUnavailable
    try:
        with Path(configured).open("rb") as stream:
            key = stream.read(129).strip()
        if len(key) != 44:
            raise ValueError("invalid key length")
        return Fernet(key)
    except (OSError, ValueError) as exc:
        raise VaultUnavailable from exc


def seal(secret: str) -> str:
    """配置写事务之前加密；数据库只持有此密文。输入不得进入日志或repr。"""
    return cipher().encrypt(secret.encode("utf-8")).decode("ascii")


def reveal(encrypted: str) -> str:
    """解密失败明确停用测试，不尝试将密文当Key发送，不打印底层异常。"""
    try:
        return cipher().decrypt(encrypted.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError, ValueError) as exc:
        raise VaultUnavailable from exc
