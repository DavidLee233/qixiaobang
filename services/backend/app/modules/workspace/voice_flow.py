"""短语音应用门面：认证路由确认后，只建立本人ASR-only持久任务。

HTTP负责严格DTO及逐次确认；本门面重验精确音频引用，业务授权仍由原
TaskExecutionAccess提供。不读取文件、不联网、不提交、不新建消息/会话。
worker随后在事务外检查真实WAV，再以独立短事务重验60秒限制和原预算。
"""

from typing import TYPE_CHECKING, Any

from app.modules.task_execution.public import ExecutionError, SourceRef

if TYPE_CHECKING:
    from .task_flow import TaskFlow


def create_voice(flow: "TaskFlow", title: str, key: str, source: SourceRef) -> dict[str, Any]:
    """在现有请求事务内创建/复取稳定任务；同键换来源仍由执行器幂等守卫拒绝。

    必须由已认证且confirmed为true的HTTP接线调用；任务及文件均限定当前
    tenant+owner。关闭生产开关时flow会保留可解释blocked而非假转写成果。
    这里不采用任何客户端duration/URL，也不借用会议纪要或聊天模型。
    """
    if not isinstance(source, SourceRef) or source.kind != "audio":
        raise ExecutionError("voice_requires_audio", 422)
    return flow.create("voice", title, key, (source,))


def lookup_voice(flow: "TaskFlow", key: str) -> dict[str, Any]:
    """按本人固定请求键找回提交结果，避免响应丢失后用新键重复付费。

    仓储已固定tenant+owner，kind也固定voice；不开放跨主体或任意任务搜索。
    与创建相同的数据库唯一键确保最多一条；删除保留的幂等墓碑不作为成果返回。
    visible继续逐次重验来源，不能从宿主缓存取回已失去授权的转写文本。
    """
    if not isinstance(key, str) or not 0 < len(key) <= 100:
        raise ExecutionError("invalid_request_key", 422)
    rows = flow.workspace.store.rows("Task", kind="voice", request_key=key)
    items = [flow.visible(row) for row in rows if row["status"] != "deleted"]
    if len(items) > 1:
        raise ExecutionError("host_task_conflict")
    return {"items": items, "total": len(items)}
