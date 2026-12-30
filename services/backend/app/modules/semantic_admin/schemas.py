"""固定语义能力 DTO；没有任意 headers、请求模板或临时目标覆盖入口。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

Purpose = Literal["memory_embedding", "memory_rerank"]
PURPOSES = ("memory_embedding", "memory_rerank")


class ConfigurationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: int = Field(ge=0)
    protocol: Literal["openai_embeddings", "generic_rerank_v1"]
    base_url: str = Field(min_length=10, max_length=500)
    model_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    timeout_seconds: int = Field(default=30, ge=5, le=60)
    index_version: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$"
    )
    dimensions: int | None = Field(default=None, ge=1, le=8192)
    usage_unit: Literal["token", "request"] = "token"
    enabled: bool = False
    api_key: SecretStr | None = Field(default=None, max_length=4096, repr=False)
    clear_key: bool = False

    @model_validator(mode="after")
    def fixed_contract(self) -> "ConfigurationInput":
        """协议与索引空间一并验证；嵌入仅 token，重排显式选择 token/request。"""
        if self.protocol == "openai_embeddings":
            if self.index_version is None or self.dimensions is None or self.usage_unit != "token":
                raise ValueError("embedding requires index version, dimensions and token usage")
        elif self.index_version is not None or self.dimensions is not None:
            raise ValueError("rerank has no embedding index parameters")
        secret = self.api_key.get_secret_value() if self.api_key else ""
        if secret and (self.clear_key or any(ord(c) < 33 or ord(c) > 126 for c in secret)):
            raise ValueError("invalid key operation")
        return self
