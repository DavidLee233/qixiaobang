"""环境配置适配；领域层不读取运行环境。

沙盒须独立数据库和私有文件卷部署，禁止把相同数据集切换为生产。双重显式
开关避免默认开启测试发放；真正生产支付/周期权益留给后续受信任适配器。
"""

import os


def sandbox_enabled() -> bool:
    """环境与开关缺一不可，生产环境即使开关误配也不能模拟成功。"""
    return os.getenv("APP_ENV") in {"dev", "test"} and os.getenv("COMMERCE_SANDBOX") == "1"


def receipt_secret() -> bytes | None:
    """仅沙盒可用的投递凭据；不借用业务主密钥、模型 Key 或默认测试口令。"""
    value = os.getenv("QXB_PAYMENT_SANDBOX_SECRET", "")
    if (
        not sandbox_enabled()
        or not value.isascii()
        or not 32 <= len(value) <= 256
        or any(ch.isspace() for ch in value)
    ):
        return None
    return value.encode("ascii")
