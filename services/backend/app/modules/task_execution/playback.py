"""授权会议原音的只读应用编排：短事务、事务外检查、第二短事务重验。

只消费原执行意图的当前授权来源与 commerce 公开只读门面。HTTP 组合根注入
Session 工厂、认证、事务局部 RLS 和来源桥；不读取部署配置、Key 或外部服务。
GET 返回有界内存 PCM WAV，HEAD 只查元数据。两者都不领取任务、不写 probe、
不冻结时长、不接账务；失败也不改变任务。数据库异常原样传播，不能冒充删源。
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.commerce.domain import CommerceError
from app.modules.commerce.public import AudioManifest, CheckedAudio, MeetingAudio, inspect_audio

from .domain import ExecutionError, require
from .ports import TaskAccess
from .public import TaskExecution


@dataclass(frozen=True)
class _Ticket:
    """仅限本次调用内存；分片定位/授权摘要绝不返回 HTTP、队列或日志。"""

    actor: Principal = field(repr=False)
    fingerprint: str = field(repr=False)
    manifest: AudioManifest = field(repr=False)
    content_digest: str | None = field(repr=False)
    duration_ms: int | None


class AudioPlayback:
    """每个请求独立实例；不缓存主体、授权或音频，不跨请求复用读取许可。

    identify 必须验证当前访问令牌及账号；set_context 必须在每个新事务设置
    operations.context 等价的事务局部 RLS，绝不能只依赖 SQL WHERE 过滤。
    注入仅供受信组合根/隔离测试，不作为 HTTP 入参或可配置任意文件读取器。
    """

    def __init__(
        self,
        factory: Callable[[], Session],
        identify: Callable[[Session, str], Principal],
        set_context: Callable[[Session, Principal], object],
        access_factory: Callable[[Session, Principal], TaskAccess],
    ) -> None:
        self._factory = factory
        self._identify = identify
        self._set_context = set_context
        self._access_factory = access_factory

    def _capture(self, session: Session, token: str, task_id: str, segment_index: int = 0) -> _Ticket:
        """只在短事务内验证当前会话/身份/来源与 ready 分片，不读任何文件。

        显式空账务端口用于只读查询；不能使用默认装配偷偷创建预算或读取厂商
        配置。来源桥按原有 owner scope 锁串行化同意/删源，退出事务即释放。
        """
        actor = self._identify(session, token)
        self._set_context(session, actor)
        execution = TaskExecution(
            session,
            actor,
            self._access_factory(session, actor),
            accounting_factory=lambda _session, _actor: None,
        )
        snapshot = execution.playback_source(task_id)
        # 公开索引只选择原有序来源，不能替换引用；playback_source 已对整组来源
        # 重验原授权/版本/ready状态。因此另一段删除也立即阻止读取剩余原音。
        require(
            type(segment_index) is int and 0 <= segment_index < len(snapshot.sources), "audio_not_found", 404
        )
        source = snapshot.sources[segment_index]
        try:
            audio = MeetingAudio(session, actor)
            manifest = audio.plan(source.ref.id)
            require(manifest.ref == source.audio, "audio_source_changed")
            # reference/capture 已检查 probe 的 manifest 摘要及验证器版本；这里只
            # 拷贝安全标量，不让 ORM 对象或 Session 离开事务。没有 probe 也可回听，
            # 本 GET/HEAD 永不补写探测结果或改变待执行任务的可信时长。
            probe = audio.probe(source.ref.id)
            return _Ticket(
                actor,
                snapshot.fingerprint(pending_audio=True),
                manifest,
                None if probe is None else probe.content_digest,
                source.duration_ms,
            )
        except CommerceError as exc:
            raise ExecutionError(exc.code, exc.status) from None

    def head(self, token: str, task_id: str, segment_index: int = 0) -> int:
        """轻量重新授权；返回当前字节长度供 HEAD 头部使用，不聚合/解码原音。

        与 GET 使用相同身份、同意代次、任务来源和 ready manifest 规则。它不能
        证明磁盘内容未损坏，后续每次 GET 仍须重新读取并校验内容及已有摘要。
        """
        with self._factory() as session, session.begin():
            return self._capture(session, token, task_id, segment_index).manifest.ref.size_bytes

    @staticmethod
    def _check_content(ticket: _Ticket, checked: CheckedAudio) -> None:
        """已有探测证据只读核对；相同字节数的内容变化也不得悄悄当作原音。"""
        require(checked.manifest == ticket.manifest, "audio_source_changed")
        if ticket.content_digest is not None:
            require(
                checked.content_digest == ticket.content_digest and checked.duration_ms == ticket.duration_ms,
                "AUDIO_CONTENT_CHANGED",
            )

    def read(self, token: str, task_id: str, segment_index: int = 0) -> bytes:
        """一次完整有界 GET；任何重验失败都丢弃本次内存字节，不返回部分原音。

        inspect_audio 复用既有 <=10 MiB/PCM/真实帧校验，必须在首个 Session 关闭
        后执行。第二事务重新认证同一令牌，登出/停用/撤回/再同意不能沿用旧许可。
        不比较任务状态或执行版本，正常生成推进不能使仍合法原音失去回听资格；
        仍严格比较来源/同意指纹及完整 manifest，GET 不能刷新原任务指纹。
        """
        with self._factory() as session, session.begin():
            original = self._capture(session, token, task_id, segment_index)
        try:
            checked = inspect_audio(original.manifest)
        except CommerceError as exc:
            raise ExecutionError(exc.code, exc.status) from None
        with self._factory() as session, session.begin():
            current = self._capture(session, token, task_id, segment_index)
            require(current.actor == original.actor, "identity_changed", 403)
            require(current.fingerprint == original.fingerprint, "source_or_authorization_changed")
            require(current.manifest == original.manifest, "audio_source_changed")
            self._check_content(original, checked)
            self._check_content(current, checked)
        # 退出第二短事务后才将字节交 HTTP；不创建临时副本、URL 或持久下载许可。
        return checked.data
