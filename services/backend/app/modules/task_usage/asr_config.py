"""独立 ASR 部署配置：冻结连接身份，逐次重验，不访问网络或原音频。

此模块只接受部署环境指定的路径，不接受任务、HTTP 或 ObjectRef 提供路径。
Key 文件存放既有 model_admin.vault.seal 的 Fernet 密文，解密复用原主密钥；
不生成主密钥，不引入另一套加密或明文降级。文件有界小读可在短事务内执行。
快照可进入任务预算 JSON，但只包含连接字段与配置/密文摘要，绝不包含 Key、
密文或文件路径。摘要用于配置代次核对，不作为权限或可恢复的秘密容器。
"""

from dataclasses import dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from app.modules.model_admin.vault import VaultUnavailable, reveal
from app.modules.task_execution.domain import ExecutionError
from app.providers.adapters.asr import ASRAdapterConfig
from app.providers.common import ProviderError

# 8192 字符的认证 Key 经既有 Fernet 封装后仍小于此上限；多读一字节识别超限，
# 不依赖部署文件声明的大小，不将非法文件内容带入异常或日志。
MAX_CIPHERTEXT_BYTES = 16 * 1024
_DEFAULTS = {
    "QXB_ASR_ENABLED": "0",
    "QXB_ASR_PROTOCOL": "openai_audio_verbose",
    "QXB_ASR_BASE_URL": "",
    "QXB_ASR_MODEL_ID": "",
    "QXB_ASR_ALLOWED_HOSTS": "",
    "QXB_ASR_TIMEOUT_SECONDS": "30",
    "QXB_ASR_KEY_FILE": "",
    "QXB_MODEL_MASTER_KEY_FILE": "",
}


@dataclass(frozen=True, slots=True)
class _Deployment:
    """每次读取的一份不可变环境视图；路径仅在内存中使用并隐藏 repr。

    全量原值参与摘要，连允许名单、路径或开关的变化也使旧任务失效；不会因
    新配置仍可工作就把旧任务静默切换过去。部署轮换应原子替换文件并暂停出站，
    本模块不锁部署文件、不修改文件，不承诺跨进程配置更新的原子性。
    """

    values: tuple[tuple[str, str], ...] = field(repr=False)

    def load(self) -> tuple[dict[str, Any], ASRAdapterConfig]:
        """返回可持久化快照与仅供当前调用装配的内存连接；失败只给固定码。"""
        values = dict(self.values)
        try:
            if values["QXB_ASR_ENABLED"] != "1":
                raise ValueError
            key_path = values["QXB_ASR_KEY_FILE"].strip()
            if not key_path or not values["QXB_MODEL_MASTER_KEY_FILE"].strip():
                raise ValueError
            hosts = tuple(
                sorted(
                    {
                        host.strip().lower()
                        for host in values["QXB_ASR_ALLOWED_HOSTS"].split(",")
                        if host.strip()
                    }
                )
            )
            # 先用无秘密的占位认证值执行同一协议/连接校验，禁止错误目标触发读 Key。
            # 构造配置不做 DNS 或 HTTP；超时沿用 ConnectionConfig 的 (0, 60] 秒范围。
            connection = ASRAdapterConfig(
                base_url=values["QXB_ASR_BASE_URL"],
                model_id=values["QXB_ASR_MODEL_ID"],
                timeout_seconds=float(values["QXB_ASR_TIMEOUT_SECONDS"]),
                allowed_hosts=hosts,
                protocol=values["QXB_ASR_PROTOCOL"],
                api_key="deployment-validation",
            )
            path = Path(key_path)
            if not path.is_file():
                raise ValueError
            with path.open("rb") as stream:
                ciphertext = stream.read(MAX_CIPHERTEXT_BYTES + 1)
            if not ciphertext or len(ciphertext) > MAX_CIPHERTEXT_BYTES:
                raise ValueError
            config = replace(connection, api_key=reveal(ciphertext.decode("ascii").strip()))
            frozen = {
                "capability": "asr",
                "base_url": config.base_url,
                "model_id": config.model_id,
                "timeout_seconds": config.timeout_seconds,
                "protocol": config.protocol,
                # JSON 往返后仍可精确核对，不把 tuple/list 差异当成配置轮换。
                "allowed_hosts": list(hosts),
                "configuration_sha256": hashlib.sha256(
                    json.dumps(self.values, ensure_ascii=True).encode("ascii")
                ).hexdigest(),
                "key_ciphertext_sha256": hashlib.sha256(ciphertext).hexdigest(),
            }
            return frozen, config
        except (OSError, ValueError, UnicodeError, VaultUnavailable, ProviderError):
            # 不传播底层异常，避免泄露 Key、文件路径和解析输入。没有网络重试或备用路由。
            raise ExecutionError("asr_not_ready") from None


def _deployment() -> _Deployment:
    return _Deployment(tuple((name, os.environ.get(name, default)) for name, default in _DEFAULTS.items()))


def asr_snapshot() -> dict[str, Any] | None:
    """准入时读取受控配置；关闭、缺失或不可解密均保持不可用，不冻结错误配置。

    返回独立字典，供预算层作为冻结连接持久化；后续不会用新配置覆盖该字典。
    不检查账号余额或企业授权，那些约束继续由原任务准入与发送许可处理。
    """
    try:
        frozen, _ = _deployment().load()
        return frozen
    except ExecutionError:
        return None


def validated_asr_config(snapshot: dict[str, Any]) -> ASRAdapterConfig:
    """每次重读全配置与密文并解密；任何变化拒绝旧任务，不自动改厂商或型号。

    validate 使用时立即丢弃返回连接；resolve 使用时只将明文交给适配器内存。
    即使密文摘要没变也重新解密，以捕获主密钥失效、文件移除或权限撤回。
    """
    try:
        current, config = _deployment().load()
        if current != snapshot:
            raise ExecutionError("model_configuration_changed")
        return config
    except ExecutionError:
        raise ExecutionError("model_configuration_changed") from None
