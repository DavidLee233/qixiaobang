"""运营核对DTO；不接受任意金额、企业、价格、模型或成果，严格区分token/毫秒。"""

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.modules.task_execution.domain import require


class ResolutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    action: Literal["settle", "release", "settle_capped"]
    input_tokens: int | None = Field(default=None, ge=0, le=10**12)
    output_tokens: int | None = Field(default=None, ge=0, le=10**12)
    audio_ms: int | None = Field(default=None, ge=0, le=10**12)
    request_count: int | None = Field(default=None, ge=0, le=10**12)
    evidence_ref: str = Field(min_length=3, max_length=160, pattern=r"^[A-Za-z0-9._:/-]+$")
    reason: str = Field(min_length=5, max_length=300)

    @field_validator("reason")
    @classmethod
    def reason_text(cls, value: str) -> str:
        if len(value.strip()) < 5 or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("请填写核对原因，不要填写密钥或账单全文")
        return value.strip()

    def usage(self, unit: str) -> dict[str, Any]:
        if unit == "request":
            require(
                self.request_count is not None
                and self.audio_ms is None
                and self.input_tokens is None
                and self.output_tokens is None,
                "TASK_USAGE_UNIT_MISMATCH",
                422,
            )
            return {"request_count": self.request_count}
        if unit == "audio_ms":
            require(
                self.audio_ms is not None
                and self.input_tokens is None
                and self.output_tokens is None
                and self.request_count is None,
                "TASK_USAGE_UNIT_MISMATCH",
                422,
            )
            return {"audio_ms": self.audio_ms}
        require(
            unit == "token"
            and self.audio_ms is None
            and self.request_count is None
            and self.input_tokens is not None
            and self.output_tokens is not None,
            "TASK_USAGE_UNIT_MISMATCH",
            422,
        )
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}
