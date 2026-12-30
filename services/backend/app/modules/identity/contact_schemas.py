"""外部身份 DTO：拒绝客户端传用户 ID、角色、厂商地址或过期时间。"""

import re
from typing import Literal, Self
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .schemas import Installation


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Address(Strict):
    channel: Literal["phone", "email"]
    target: str = Field(min_length=3, max_length=254, repr=False)

    @model_validator(mode="after")
    def normalize(self) -> Self:
        text = self.target.strip()
        if self.channel == "phone":
            digits = text.removeprefix("+86").strip()
            if not re.fullmatch(r"1[3-9][0-9]{9}", digits):
                raise ValueError("手机号格式有误")
            self.target = "+86" + digits
        else:
            local, sep, domain = text.partition("@")
            if (
                not sep
                or not re.fullmatch(r"[A-Za-z0-9_+.-]{1,64}", local)
                or local.startswith(".")
                or local.endswith(".")
                or ".." in local
                or "." not in domain
                or any(
                    not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                    for part in domain.split(".")
                )
            ):
                raise ValueError("邮箱格式有误")
            self.target = text.lower()
        return self

    def mask(self) -> str:
        if self.channel == "phone":
            return self.target[3:6] + "****" + self.target[-4:]
        return self.target[:1] + "***@***." + self.target.rsplit(".", 1)[-1]


class Send(Address):
    purpose: Literal["register", "login", "bind", "reset"]


class Confirm(Address):
    code: str = Field(pattern=r"^[0-9]{6}$", repr=False)
    password: str = Field(min_length=10, max_length=256, repr=False)


class Register(Confirm, Installation):
    consent: bool
    invite_token: str | None = Field(default=None, min_length=20, max_length=200, repr=False)


class ContactLogin(Address, Installation):
    password: str | None = Field(default=None, min_length=10, max_length=256, repr=False)
    code: str | None = Field(default=None, pattern=r"^[0-9]{6}$", repr=False)

    @model_validator(mode="after")
    def one_method(self) -> Self:
        if (self.password is None) == (self.code is None):
            raise ValueError("仅选一种登录方式")
        return self


class ProviderInput(Strict):
    vendor: Literal["aliyun", "tencent", "smtp"]
    version: int = Field(ge=0)
    signature: str = Field(max_length=100, pattern=r"^[^\x00-\x1f\x7f]*$")
    template: str = Field(default="", max_length=100, pattern=r"^[A-Za-z0-9_]*$")
    app_id: str = Field(default="", max_length=32, pattern=r"^[0-9]*$")
    enabled: bool
    daily_limit: int = Field(ge=1, le=10000)
    key_id: str = Field(default="", max_length=256, repr=False, pattern=r"^[!-~]*$")
    secret: str = Field(default="", max_length=512, repr=False, pattern=r"^[ -~]*$")
    clear: bool = False
    password: str = Field(min_length=10, max_length=256, repr=False)
