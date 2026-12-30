"""核对输入不接受任意积分、租户、价格或答案，积分由任务冻结单价推导。"""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ResolutionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    action: Literal["settle", "release", "settle_capped"]
    input_tokens: int = Field(ge=0, le=10**12)
    output_tokens: int = Field(ge=0, le=10**12)
    evidence_ref: str = Field(min_length=3, max_length=160, pattern=r"^[A-Za-z0-9._:/-]+$")
    reason: str = Field(min_length=5, max_length=300)

    @field_validator("reason")
    @classmethod
    def bounded_reason(cls, value: str) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in value) or len(value.strip()) < 5:
            raise ValueError("请填写核对原因，不要填写密钥或账单全文")
        return value.strip()

    @model_validator(mode="after")
    def release_requires_confirmed_zero(self) -> "ResolutionInput":
        if self.action == "release" and (self.input_tokens or self.output_tokens):
            raise ValueError("仅有依据确认零用量才可释放；用量未知时不能结案")
        return self
