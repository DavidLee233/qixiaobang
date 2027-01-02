"""输入 DTO：拒绝权属/隐藏状态等额外字段，所有文本和集合均有界。"""

from typing import Any, Literal

import regex
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Version(Input):
    version: int = Field(ge=0)


class ProfileInput(Version):
    nickname: str = Field(min_length=1, max_length=200)
    gender: Literal["male", "female", "unknown"] = "unknown"
    avatar_file_id: str | None = Field(default=None, max_length=36)
    position: str = Field(default="", max_length=100)

    @field_validator("nickname")
    @classmethod
    def nickname_length(cls, value: str) -> str:
        # Unicode扩展字素簇计数，组合音标/家庭emoji只算一个用户可见字符。
        if len(regex.findall(r"\X", value)) > 20:
            raise ValueError("昵称最多20个用户可见字符")
        return value


class DraftInput(Version):
    values: dict[str, str] = Field(max_length=10)


class PublishInput(Input):
    draft_version: int = Field(ge=1)
    profile_version: int = Field(ge=0)


class TitleInput(Input):
    title: str = Field(min_length=1, max_length=100)


class RenameInput(Version, TitleInput):
    pass


class MessageInput(Input):
    content: str = Field(min_length=1, max_length=20000)
    client_id: str = Field(min_length=1, max_length=100)


class TaskInput(TitleInput):
    request_key: str = Field(min_length=1, max_length=100)


class TaskSource(Input):
    kind: Literal["message", "audio"]
    id: str = Field(min_length=1, max_length=36)
    version: int = Field(ge=1, strict=True)


class GenerationInput(TaskInput):
    # 旧客户端仅传标题仍维持 blocked 兼容；有来源时必须逐次确认。
    sources: list[TaskSource] = Field(default_factory=list, max_length=64)
    confirmed: bool = Field(default=False, strict=True)


class ReportInput(GenerationInput):
    """本人明确确认的大纲；只接受名称，不接收正文、游标或内部检查点。"""

    report_sections: list[str] = Field(default_factory=list, max_length=16)

    @field_validator("report_sections")
    @classmethod
    def report_plan(cls, value: list[str]) -> list[str]:
        from app.modules.task_execution.report import checked_plan
        from app.modules.task_execution.domain import ExecutionError

        try:
            checked_plan(tuple(value))
        except ExecutionError:
            raise ValueError("分章报告需要2至16个不重复的章节名，每章1至200字且不含控制字符") from None
        return value


class MeetingInput(GenerationInput):
    """有序原音上限属于会议用途；不扩大报告/情报或短语音的选材权限。

    保留空列表兼容旧标题占位入口；实际转写仍强制1..24份本人ready原音，
    时长与内容均由worker验证，HTTP不接收客户端自报的时长或费用。
    """

    sources: list[TaskSource] = Field(default_factory=list, max_length=24)


class VoiceInput(TaskInput):
    """短语音只接受一个已上传原音引用，不接受正文、厂商、时长或计费参数。"""

    source: TaskSource
    confirmed: bool = Field(strict=True)


class MemoryInput(Input):
    category: Literal["user_profile", "user_preference", "business", "strategy", "knowledge"]
    key: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=10000)
    status: Literal["active", "disabled"] = "active"
    valid_until: str | None = Field(default=None, max_length=60)


class MemoryCreate(MemoryInput):
    source_message_id: str | None = Field(default=None, max_length=36)


class MemoryUpdate(MemoryInput, Version):
    pass


class SharePreview(Input):
    conversation_id: str = Field(min_length=1, max_length=36)
    message_ids: list[str] = Field(min_length=1, max_length=100)


class ShareCreate(SharePreview):
    expires_at: str = Field(max_length=60)


class MeetingDeliveryPreview(Input):
    # 默认不公开逐字稿；不能将字符串 "false" 强转成实际授权。
    include_transcript: bool = Field(default=False, strict=True)


class MeetingShareCreate(MeetingDeliveryPreview):
    version: int = Field(ge=1, strict=True)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expires_at: str = Field(max_length=60)
    confirmed: bool = Field(strict=True)


class ReportDeliveryPreview(Input):
    # 报告详情所选的宿主版本不可被后台替换成最新版本；过期必须重新打开。
    version: int = Field(ge=1, strict=True)
    archived: bool = Field(default=False, strict=True)


class ReportArchiveCreate(Input):
    # 归档只接受本人已预览当前成果的确认，不允许上传正文、授权证明或历史状态。
    version: int = Field(ge=1, strict=True)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: bool = Field(strict=True)


class ReportShareCreate(ReportDeliveryPreview):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expires_at: str = Field(max_length=60)
    confirmed: bool = Field(strict=True)


class WatchInput(Version):
    enabled: bool
    auto_extract: bool = False
    memory_mode: Literal["off", "review", "automatic"] = "review"


class IntelligenceAssociationInput(Version):
    # 独立确认不能由旧版总开关或自动提取设置隐式授予。额外字段由Input拒绝。
    use_company_profile: bool = Field(strict=True)
    use_memories: bool = Field(strict=True)
    change_rule: Literal["legacy", "evidence-v1", "baseline-v1"]
    confirmed: bool = Field(default=False, strict=True)


class TopicReview(Input):
    version: int = Field(strict=True, ge=1)
    decision: Literal["accept", "dismiss"]
    confirmed: bool = Field(strict=True)


class TopicInput(Input):
    text: str = Field(min_length=1, max_length=500)
    enabled: bool = True


class TopicUpdate(TopicInput, Version):
    pass


class ConsentInput(Version):
    legal_version: str = Field(max_length=100)


class FeedbackInput(Input):
    content: str = Field(min_length=1, max_length=4000)
    contact: str | None = Field(default=None, max_length=200)


class DiagnosticInput(Input):
    entries: list[dict[str, Any]] = Field(max_length=200)


class DiagnosticSubmit(DiagnosticInput):
    confirmed: bool


class DeleteAccountInput(Input):
    # 注销是不可逆的身份确认。密码必须与注册、登录时的原始字符串逐字一致，
    # 不能套用普通表单去首尾空白的规则，否则既会拒绝正确密码，也会误接受
    # 附加空格的错误输入。仅对该单字段请求关闭裁剪，仍继承拒绝额外字段的限制。
    model_config = ConfigDict(str_strip_whitespace=False)

    confirmation_password: str = Field(min_length=1, max_length=256)
