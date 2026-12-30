"""候选接口 DTO：客户端只提交版本，不能伪造事实、来源和处理状态。"""

from pydantic import BaseModel, ConfigDict, Field


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class ModelConfirmation(BaseModel):
    """独立、严格的逐候选出站确认；不收来源正文或客户端选择的模型/预算。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    confirmed: bool


class MeetingMemoryConfirmation(BaseModel):
    """会议逐次明确授权；version 是会议宿主版本，不能传来源正文或自动模式。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    confirmed: bool
