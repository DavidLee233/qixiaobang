"""只读 SSE 交付：按游标发送当前有效累计快照，不触发生成或重放付费请求。

每次采样独立鉴权、建立 RLS 及短事务；事务在 yield 前关闭。历史片段不归档，
重连取最新有效版本，来源失效后不会重放旧正文。连接有界，客户端可用同一
任务及版本重新读取；网络中断不代表后台任务失败，也不取消已发生用量。
"""

import asyncio
import json
import time
from typing import Any
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.core import bearer, engine
from app.identity import authenticate
from app.operations import context
from app.modules.workspace.public import ChatAccess
from .application import Chat
from .execution import ExecutionRepository
from .infrastructure import Repository
from .interfaces import call
from .schemas import public_run

router = APIRouter(tags=["chat-runs"])
CONNECTION_SECONDS = 20.0
POLL_SECONDS = 0.4


def snapshot(token: str, run_id: str) -> dict[str, Any]:
    """不可复用上一次主体；登出、成员失效及来源变化在下一次采样生效。"""
    with Session(engine) as session, session.begin():
        actor = authenticate(session, token)
        context(session, actor)
        chat = Chat(
            Repository(session, actor), ChatAccess(session, actor), ExecutionRepository(session, actor)
        )
        return public_run(call(chat.get, run_id))


async def frames(token: str, run_id: str, after: int, initial: dict[str, Any]) -> AsyncIterator[str]:
    """同版本允许抑制正文快照，以清空来源失效后的旧内容；不倒退版本游标。"""
    deadline = time.monotonic() + CONNECTION_SECONDS
    current = initial
    previous: dict[str, Any] | None = None
    while True:
        version = int(current["version"])
        # 每条新连接先交付当前有效快照，即使游标相同：来源/授权失效可能
        # 不改变任务版本，省略首帧会让重连客户端继续保留先前的敏感正文。
        if previous is None or version > after or current != previous:
            payload = json.dumps(jsonable_encoder(current), ensure_ascii=False, separators=(",", ":"))
            yield f"id: {version}\nevent: snapshot\ndata: {payload}\n\n"
            after = max(after, version)
        previous = current
        if current["status"] not in {"queued", "running", "stopping"} or time.monotonic() >= deadline:
            yield "event: closed\ndata: {}\n\n"
            return
        await asyncio.sleep(POLL_SECONDS)
        try:
            current = await run_in_threadpool(snapshot, token, run_id)
        except Exception:
            # 头部已经发出后不能再变更 HTTP 状态。清空临时内容并结束本连接，
            # 不外显身份/SQL/原始异常，也不把读失败转成付费任务重试。
            yield "event: invalidated\ndata: {}\n\n"
            return


@router.get("/chat-runs/{run_id}/stream", operation_id="streamChatRun", response_class=StreamingResponse)
async def stream_run(
    run_id: str,
    after: int = Query(0, ge=0),
    last_event_id: str | None = Header(None, max_length=12, pattern=r"^[0-9]+$"),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> StreamingResponse:
    if credentials is None:
        raise HTTPException(401, "请先登录")
    token = credentials.credentials
    initial = await run_in_threadpool(snapshot, token, run_id)
    cursor = max(after, int(last_event_id or "0"))
    return StreamingResponse(
        frames(token, run_id, cursor, initial),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
