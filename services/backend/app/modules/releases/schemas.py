"""发行清单与传输DTO；build是同渠道单调递增整数，不能比较展示版本字符串。"""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Platform = Literal["android", "ios"]
Channel = Literal["direct", "play", "app_store", "testflight"]


class Release(BaseModel):
    """运维提供的公开元数据；不得写入密钥、内部主机或个人信息。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    platform: Platform
    channel: Channel
    latest_build: int = Field(ge=1, le=2147483647)
    latest_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=40)
    minimum_build: int = Field(ge=1, le=2147483647)
    release_notes: str = Field(max_length=4000)
    update_url: str = Field(max_length=2048)

    @model_validator(mode="after")
    def consistent(self) -> "Release":
        """拒绝无可用目标的最低版本，避免错误清单造成升级死循环。"""
        if self.minimum_build > self.latest_build:
            raise ValueError("minimum_build exceeds latest_build")
        if (self.platform == "android") != (self.channel in {"direct", "play"}):
            raise ValueError("platform/channel mismatch")
        return self


class CheckResult(BaseModel):
    platform: Platform
    channel: Channel
    current_build: int
    latest_build: int | None
    latest_version: str | None
    minimum_build: int | None
    status: Literal["current", "optional", "required", "unconfigured"]
    release_notes: str
    update_url: str | None
