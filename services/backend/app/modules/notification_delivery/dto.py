"""设备登记与客户端回执严格DTO；拒绝任意URL、标题、租户或投递状态写入。"""

from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, SecretStr


class StrictDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Registration(StrictDTO):
    installation_id: UUID
    platform: Literal["android", "ios"]
    channel: Literal["unconfigured", "synthetic"]
    token: SecretStr = Field(min_length=1, max_length=4096)
    permission: Literal[True]
    version: int = Field(default=0, ge=0)


class Version(StrictDTO):
    version: int = Field(ge=1)


class Receipt(StrictDTO):
    device_id: UUID
    event_id: UUID
    state: Literal["received", "opened"]
