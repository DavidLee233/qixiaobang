"""会议逐次授权用例：只创建/恢复候选，复用既有提取、预算及逐事实确认。

一次本人会议宿主版本只有一个候选，唯一键兜底，所有写入在本人锁后进行。
请求不得传入正文、事实、模型或权属；重复请求只读原候选，不刷新授权代次。
"""

from typing import Any

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.workspace.meeting_memory import MeetingMemoryAccess
from app.modules.workspace.memory_access import MemoryAccess
from .application import Candidates, FROZEN
from .domain import CandidateError
from .infrastructure import Repository
from .sources import meeting_key


class MeetingCandidates:
    def __init__(self, session: Session, actor: Principal):
        self.source = MeetingMemoryAccess(session, actor)
        self.candidates = Candidates(Repository(session, actor), MemoryAccess(session, actor))

    @staticmethod
    def key(identifier: str) -> str:
        try:
            return meeting_key(identifier)
        except ValueError:
            raise CandidateError(404, "not_found", "会议不存在或不可访问") from None

    @staticmethod
    def view(row: dict[str, Any], *, stale: bool = False) -> dict[str, Any]:
        """只交付稳定ID、候选CAS版本与安全状态；不返回转写、事实或内部授权戳。"""
        return {"id": row["id"], "version": row["version"], "status": "stale" if stale else row["status"]}

    def request(self, identifier: str, version: int, confirmed: bool) -> dict[str, Any]:
        key = self.key(identifier)
        if type(confirmed) is not bool or not confirmed:
            raise CandidateError(422, "meeting_memory_confirmation_required", "请明确确认本次会议记忆提取")
        snapshot = self.source.snapshot(identifier)
        if snapshot["source_version"] != version:
            raise CandidateError(409, "version_conflict", "会议已变化，请刷新后重新确认")
        rows = self.candidates.store.rows(message_id=key, source_version=version, limit=1)
        if rows:
            row = rows[0]
            if any(row[name] != snapshot[name] for name in FROZEN):
                raise CandidateError(409, "candidate_stale", "来源或授权已变化，请勿重复使用旧授权")
        else:
            row = self.candidates.store.add(message_id=key, **{name: snapshot[name] for name in FROZEN})
        return self.view(row)

    def read(self, identifier: str, version: int) -> dict[str, Any]:
        """未知写入后手动按原宿主版本查询；不建行、不恢复授权、不重排提取。

        来源失效只投影 stale，不修改候选/模型/预算；删除或他人会议不可枚举。
        已确认来源失效同样只返回安全状态，原费用仍由既有用量页面核对。
        """
        key = self.key(identifier)
        self.source.meeting(identifier)
        rows = self.candidates.store.rows(message_id=key, source_version=version, limit=1)
        if not rows:
            raise CandidateError(404, "candidate_not_found", "该会议版本尚无记忆候选")
        row = rows[0]
        return self.view(row, stale=self.candidates.current(row) is None)
