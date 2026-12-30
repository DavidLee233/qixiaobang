"""HTTP 边界只接受已注册的能力。协议、路径及可选域名由部署端绑定。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

Kind = Literal["search", "web", "document", "ocr"]
# 下标是 PostgreSQL 事务锁编号，新能力只允许追加。
KINDS: tuple[Kind, ...] = ("search", "web", "document", "ocr")


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    version: int = Field(ge=0, le=2147483646)


class Confirmation(Revision):
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def explicit_confirmation(cls, value: bool) -> bool:
        if not value:
            raise ValueError("confirmation required")
        return value


class Limits(BaseModel):
    """同一能力的平台总闸。分为整数人民币分，未知价格不能解释为免费。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    max_concurrent: int = Field(ge=1, le=32)
    daily_calls: int = Field(ge=1, le=100_000)
    unit_cost_fen: int | None = Field(ge=0, le=1_000_000)
    daily_budget_fen: int | None = Field(ge=0, le=1_000_000_000)

    @model_validator(mode="after")
    def require_pair(self) -> "Limits":
        if (self.unit_cost_fen is None) != (self.daily_budget_fen is None):
            raise ValueError("unit cost and daily budget must be configured together")
        return self


# 从未发布或旧版缺少整组字段时才使用默认。残缺的 limits 不得静默放宽。
DEFAULT_LIMITS = Limits(max_concurrent=4, daily_calls=1000, unit_cost_fen=None, daily_budget_fen=None)


class Usage(BaseModel):
    """只对运营者返回合计；不暴露租户、用户、原始任务或请求内容。"""

    utc_day: str
    active: int
    calls: int
    estimated_fen: int
    unpriced: int
    uncertain: int


class Provider(BaseModel):
    """部署目录的只读选项。客户端回传完整快照，服务端必须重新匹配，不能直接执行。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    adapter: Literal["bocha_v1", "search_json_v1", "mineru_v4"]
    endpoint: str = Field(max_length=300)
    stamp: str = Field(pattern=r"^[a-f0-9]{64}$")


class Options(BaseModel):
    """可持久化字段白名单。即使未来输入新增控制字段，也不能被整体存入 JSON。"""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    credential: Literal["deployment", "vault", "none"]
    timeout_seconds: int = Field(ge=1, le=8)
    daily_runs: int = Field(ge=1, le=1000)
    daily_scans: int = Field(ge=1, le=24)
    hosts: list[str] = Field(max_length=20)
    limits: Limits = DEFAULT_LIMITS
    provider: Provider | None = Field(default=None, exclude_if=lambda value: value is None)


class DraftInput(Options, Revision):
    api_key: SecretStr | None = Field(default=None, repr=False, max_length=4096)
    clear_key: bool = False

    @field_validator("api_key")
    @classmethod
    def printable_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and any(not 33 <= ord(c) <= 126 for c in value.get_secret_value()):
            raise ValueError("invalid credential")
        return value


class PublicOptions(Options):
    has_api_key: bool


class Configuration(BaseModel):
    kind: Kind
    providers: list[Provider] = Field(default_factory=list, exclude_if=lambda value: not value)
    usage: Usage
    version: int
    published_version: int
    state: Literal["deployment", "enabled", "disabled"]
    adapter: Literal["bocha_v1", "public_web", "mineru_v4", "ocr_json_v1"]
    endpoint: str
    storage_ready: bool
    deployment_key_present: bool
    allowed_hosts: list[str]
    draft: PublicOptions | None
    published: PublicOptions | None


class ConfigurationResponse(BaseModel):
    data: Configuration


class ProbeResult(BaseModel):
    kind: Kind
    version: int
    synthetic: Literal[True]
    passed: Literal[True]
    sample_count: int
    elapsed_ms: int
    details: str


class ProbeResponse(BaseModel):
    data: ProbeResult
