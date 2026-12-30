"""认证输入 DTO：接口长度约束不替代应用层身份与邀请校验。"""

from pydantic import BaseModel, ConfigDict, Field


class Installation(BaseModel):
    """随机安装标识只用于合并席位，不能替代密码、验证码或会话令牌。"""

    device_id: str | None = Field(default=None, pattern="^[a-f0-9]{64}$", repr=False)
    device_name: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")


class Login(Installation):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(min_length=3, max_length=100)
    password: str = Field(min_length=10, max_length=256)


class Accept(Login):
    invite_token: str = Field(min_length=20, max_length=200)


class Refresh(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=200)
