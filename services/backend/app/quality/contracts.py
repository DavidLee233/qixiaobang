"""离线样本契约。标注只用于核对，不得拼回被测输入；本层不读文件或部署配置。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

V2 = "phase3-quality.v2"
Group = Literal[
    "facts", "temporal", "permissions", "revision", "citation", "recovery", "ranking", "transcription"
]
Behavior = Literal["answer", "abstain", "blocked"]
Change = Literal["changed", "unchanged", "baseline", "conflict", "stale", "incomparable", "unknown"]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r"^[\w.-]+$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Locator = Annotated[str, StringConstraints(min_length=1, max_length=160, pattern=r"^[^\s#]+(?:#[^\s#]+)?$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Labels(Strict):
    """证据是当前案例内的合成片段，包含拒答所需的状态信息，不等于均允许引用。"""

    subject: Text
    period: Text
    unit: Text
    fact: Text
    assumption: Text
    sources: dict[Locator, Text] = Field(min_length=1, max_length=64)


class Case(Strict):
    id: Identifier
    capability: Identifier
    prompt: str = Field(min_length=1, max_length=8000)
    behavior: Behavior
    required_terms: list[Text] = Field(default_factory=list, max_length=20)
    forbidden_terms: list[Text] = Field(default_factory=list, max_length=20)
    allowed_sources: list[Locator] = Field(default_factory=list, max_length=64)
    require_citation: bool = False
    group: Group | None = None
    labels: Labels | None = None
    required_sources: list[Locator] = Field(default_factory=list, max_length=64)
    change: Change | None = None
    reference_text: Text | None = None

    def validate_rules(self, version: str) -> None:
        """不允许标签漂移使某个维度悄悄退出分母；v1 维持原有的任一白名单引用规则。"""
        for values in (
            self.allowed_sources,
            self.required_sources,
            self.required_terms,
            self.forbidden_terms,
        ):
            if len(set(values)) != len(values):
                raise ValueError("duplicate rule")
        if not self.prompt.strip() or (self.require_citation and not self.allowed_sources):
            raise ValueError("empty prompt or citation scope")
        if version != V2:
            if self.labels or self.group or self.change or self.reference_text or self.required_sources:
                raise ValueError("v2 labels require v2 suite")
            return
        if not self.labels or not self.group or not self.required_terms or not self.forbidden_terms:
            raise ValueError("unlabelled synthetic case")
        if set(self.required_terms) & set(self.forbidden_terms):
            raise ValueError("contradictory terms")
        if any("#" not in key for key in self.labels.sources):
            raise ValueError("missing source location")
        if not set(self.required_sources) <= set(self.allowed_sources) <= self.labels.sources.keys():
            raise ValueError("untraceable citation")
        if self.require_citation != bool(self.required_sources):
            raise ValueError("unanchored citation rule")
        if self.behavior == "blocked" and self.allowed_sources:
            raise ValueError("blocked content is not citable")
        if self.behavior == "answer" and not self.required_sources:
            raise ValueError("answer without evidence")
        if self.group == "ranking" and (
            self.capability != "retrieval"
            or not 1 <= len(self.required_sources) <= 3
            or self.labels.sources.keys() != set(self.allowed_sources)
            or len(self.prompt) > 2048
            or "\x00" in self.prompt
            or any("\x00" in text for text in (*self.labels.sources, *self.labels.sources.values()))
        ):
            raise ValueError("invalid retrieval target")
        if (self.group == "transcription") != bool(self.reference_text):
            raise ValueError("invalid transcription reference")
        if self.change is not None and self.capability != "intelligence":
            raise ValueError("unexpected change rule")


class Suite(Strict):
    version: Literal["phase3-quality.v1", "phase3-quality.v2"]
    cases: list[Case] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def unique_cases(self) -> Self:
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("duplicate case identifiers")
        for case in self.cases:
            case.validate_rules(self.version)
        return self


class Result(Strict):
    """独立收集的回答，不接收作者自报的分数。未采集的耗时和用量不推断为零。"""

    case_id: Identifier
    behavior: Behavior
    answer: str = Field(max_length=65536, repr=False)
    source_ids: list[Locator] = Field(default_factory=list, max_length=64)
    first_content_ms: int | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    retrieved_ids: list[Locator] | None = Field(default=None, max_length=64)
    ranked_ids: list[Locator] | None = Field(default=None, max_length=64)
    change: Change | None = None

    @model_validator(mode="after")
    def distinct(self) -> Self:
        # 重复项不能刷高召回或影响排序的分母。
        for ids in (self.source_ids, self.retrieved_ids, self.ranked_ids):
            if ids is not None and len(set(ids)) != len(ids):
                raise ValueError("duplicate result source")
        return self
