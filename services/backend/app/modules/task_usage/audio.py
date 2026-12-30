"""生产会议的三段式音频预检组合根，不在任何Session内读取分片。

短事务取得仍授权的来源与不可变分片；释放全部会话后聚合/校验真实PCM；另一个
短事务重验原授权及任务状态并写入最小可信证据。随后预算领取与发送许可仍走
原生命周期。字节只在本次worker内存，取消/撤回/损坏不会触发外发或修改原文件。
"""

from collections.abc import Callable
from datetime import datetime
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.commerce.public import MeetingAudio, inspect_audio
from app.modules.commerce.domain import CommerceError
from app.modules.task_execution.domain import ExecutionError
from app.modules.task_execution.ports import TaskAccess
from app.modules.task_execution.public import TaskExecution
from app.providers.common import ObjectRef


def prepare_audio(
    factory: Callable[[], Session],
    actor: Principal,
    task_id: str,
    access_factory: Callable[[Session, Principal], TaskAccess],
    set_context: Callable[[Session, Principal], object],
    clock: Callable[[], datetime],
) -> tuple[bool, Callable[[ObjectRef], bytes]]:
    """返回是否可继续及精确引用的内存读取器；不返回Session或裸分片路径。

    报告/纪要/终态没有音频预检。捕获的只是确定业务拒绝，数据库异常必须传播，
    不能把数据库暂时不可用伪装成源删除。预检失败从未发送、从未发放新额度。
    """

    def unavailable(_ref: ObjectRef) -> bytes:
        raise ExecutionError("audio_inspection_required")

    def execution(session: Session) -> TaskExecution:
        set_context(session, actor)
        return TaskExecution(session, actor, access_factory(session, actor), clock)

    try:
        with factory() as session, session.begin():
            candidate = execution(session).audio_candidate(task_id)
            if candidate is None:
                return True, unavailable
            index = execution(session).audio_segment_index(task_id)
            original = candidate.fingerprint(pending_audio=True)
            plans = tuple(MeetingAudio(session, actor).plan(source.ref.id) for source in candidate.sources)
        # 首次领取预算前必须知道全部真实时长，不能只预留一段后无限发送。其它
        # 尚无证据的段逐一探测、提交最小证据并释放字节，最后才加载当前段。
        # 已有可靠证据的其它段只重验 manifest；轮到其实际外发时再重读内容摘要。
        # 不聚合整场会议、不持24份原音，也不让文件IO占用数据库事务。
        order = [i for i, source in enumerate(candidate.sources) if i != index and source.duration_ms is None]
        order.append(index)
        for selected in order:
            checked = inspect_audio(plans[selected])
            with factory() as session, session.begin():
                current = execution(session).audio_candidate(task_id)
                if current is None or execution(session).audio_segment_index(task_id) != index:
                    return False, unavailable
                if current.fingerprint(pending_audio=True) != original:
                    raise ExecutionError("source_or_authorization_changed")
                execution(session).check_audio_duration(task_id, checked.duration_ms)
                MeetingAudio(session, actor).remember(checked)
            if selected != index:
                del checked
    except (ExecutionError, CommerceError) as exc:
        with factory() as session, session.begin():
            execution(session).fail_audio_preflight(task_id, exc.code)
        return False, unavailable

    def read(ref: ObjectRef) -> bytes:
        # 适配器只能取本次已验证的确切版本，不能借回调请求另一文件或任意URL。
        if ref != checked.manifest.ref:
            raise ExecutionError("audio_source_changed")
        return checked.data

    return True, read
