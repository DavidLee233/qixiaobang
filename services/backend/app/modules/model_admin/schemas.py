"""控制面输入DTO；API Key使用SecretStr避免默认repr泄露，响应不含Key字段。"""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

Protocol = Literal["openai_chat", "openai_responses", "anthropic_messages"]
Vendor = Literal["deepseek", "qwen", "minimax", "kimi", "glm", "anthropic", "openai", "custom"]
TaskPurpose = Literal["decision", "report", "meeting_summary", "memory_extraction", "intelligence"]


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    vendor: Vendor
    protocol: Protocol
    base_url: str = Field(min_length=10, max_length=500)
    model_id: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
    enabled: bool = False
    output_limit_field: Literal["max_tokens", "max_completion_tokens", "max_output_tokens"]
    configured_tpm: int | None = Field(default=None, ge=1, le=2147483647)
    configured_rpm: int | None = Field(default=None, ge=1, le=1000000)
    timeout_seconds: int = Field(default=30, ge=5, le=60)
    api_key: SecretStr | None = Field(default=None, max_length=4096)
    clear_key: bool = False

    @model_validator(mode="after")
    def compatible_limit(self) -> "ProfileInput":
        """只暴露已支持参数，不允许任意header/body覆盖身份、目标或测试提示。"""
        allowed = {
            "openai_chat": {"max_tokens", "max_completion_tokens"},
            "openai_responses": {"max_output_tokens"},
            "anthropic_messages": {"max_tokens"},
        }
        if self.output_limit_field not in allowed[self.protocol]:
            raise ValueError("protocol output limit mismatch")
        if self.clear_key and self.api_key and self.api_key.get_secret_value():
            raise ValueError("cannot set and clear key together")
        if self.api_key and any(ord(c) < 33 or ord(c) > 126 for c in self.api_key.get_secret_value()):
            raise ValueError("key must be printable non-whitespace ASCII")
        return self


class ProfileUpdate(ProfileInput):
    version: int = Field(ge=1)


class VersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class RoutingInput(VersionInput):
    default_profile_id: str | None = Field(default=None, max_length=36)


class DiagnosticInput(VersionInput):
    mode: Literal["availability", "latency", "throughput"]
    confirm_external: bool = False


class TaskRoutingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=0)
    profile_id: str | None = Field(default=None, min_length=1, max_length=36)
