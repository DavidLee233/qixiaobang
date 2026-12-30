"""自动情报设置DTO；HTTP不能指定模型、厂商、域名、Key或任意抓取地址。"""

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt


class SettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(ge=0)
    enabled: StrictBool
    interval_hours: StrictInt = Field(ge=1, le=168)
    queries: list[str] = Field(max_length=3)
    confirmed: StrictBool = False
