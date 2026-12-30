"""任务提供方装配边界：只复用平台明确的用途路由，不回退到决策默认模型。

获取Key只在已预留阶段的短事务内进行，客户端仅存内存；build_chat只装配不请求。
ASR由独立部署配置及受控音频读取端口装配，默认关闭，不借用聊天用途路由。
测试可显式注入实现同一端口的合成运行时，不改变NAS或真实开关。
"""

from collections.abc import Callable
from typing import Any, Protocol
from sqlalchemy.orm import Session
from app.modules.model_admin.public import chat_key, default_chat_snapshot
from app.modules.model_admin.vault import VaultUnavailable
from app.modules.model_admin.config import allowed_hosts
from app.providers.adapters.factory import ChatAdapterConfig, build_chat
from app.modules.task_execution.domain import ExecutionError
from app.modules.task_execution.handlers import Providers
from app.modules.task_usage.asr_config import asr_snapshot, validated_asr_config
from app.providers.adapters.asr import build_asr
from app.providers.common import ObjectRef


class Runtime(Protocol):
    def snapshot(self, session: Session, stage: str) -> dict[str, Any] | None: ...
    def validate(self, session: Session, stage: str, snapshot: dict[str, Any]) -> None: ...
    def resolve(self, session: Session, stage: str, snapshot: dict[str, Any]) -> Any: ...


class ModelRuntime:
    def __init__(self, read_audio: Callable[[ObjectRef], bytes] | None = None) -> None:
        """只由组合根注入受控读取器，不扩展公共 Runtime 协议或隐式读取文件。

        回调须在 worker 已提交发送许可、关闭数据库事务后才由 ASR 适配器调用；
        对象权属、版本、删除和有界读取由宿主实现。本类的 snapshot/validate/
        resolve 均不调用它；未装配时明确阻塞，不能用聊天模型或虚构结果替代。
        """
        self._read_audio = read_audio

    def snapshot(self, session: Session, stage: str) -> dict[str, Any] | None:
        if stage == "transcribe":
            return asr_snapshot()
        if stage not in {"report", "minutes", "intelligence", "memory_extraction"}:
            return None
        # 情报有独立用途路由；不能以决策/报告默认模型代替管理员未配置的接收方。
        purpose = "meeting" if stage == "minutes" else stage
        return default_chat_snapshot(session, purpose)

    def validate(self, session: Session, stage: str, snapshot: dict[str, Any]) -> None:
        if stage == "transcribe":
            validated_asr_config(snapshot)
            return
        if stage not in {"report", "minutes", "intelligence", "memory_extraction"}:
            raise ExecutionError("asr_not_ready")
        try:
            # 同一用途、路由代次、模型版本、域名允许名单和密钥存储都必须仍有效。
            chat_key(session, snapshot)
        except VaultUnavailable:
            raise ExecutionError("model_configuration_changed") from None

    def resolve(self, session: Session, stage: str, snapshot: dict[str, Any]) -> Providers:
        if stage == "transcribe":
            if self._read_audio is None:
                raise ExecutionError("asr_not_ready")
            # 同一次重验得到配置和解密 Key，不先验旧密文再另读新 Key；工厂只装配。
            return Providers(asr=build_asr(validated_asr_config(snapshot), self._read_audio))
        self.validate(session, stage, snapshot)
        key = chat_key(session, snapshot)
        return Providers(
            chat=build_chat(
                ChatAdapterConfig(
                    base_url=snapshot["base_url"],
                    model_id=snapshot["model_id"],
                    api_key=key,
                    timeout_seconds=snapshot["timeout_seconds"],
                    allowed_hosts=tuple(allowed_hosts()),
                    vendor=snapshot["vendor"],
                    protocol=snapshot["protocol"],
                    output_limit_field=snapshot["output_limit_field"],
                )
            )
        )
