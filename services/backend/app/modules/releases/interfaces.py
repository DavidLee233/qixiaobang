"""匿名只读发行检查。安装前/退出后同样可用，不要求或记录身份令牌。"""

from typing import Annotated
from fastapi import APIRouter, HTTPException, Query, Response
from app.modules.releases.application import check_release
from app.modules.releases.infrastructure import ManifestUnavailable, read_releases
from app.modules.releases.schemas import Channel, CheckResult, Platform
from app.modules.releases.notes import NoteVersion, NotesPlatform, NotesUnavailable, read_notes

router = APIRouter(tags=["releases"])


@router.get("/releases/notes/{platform}", response_model=list[NoteVersion])
def notes(platform: NotesPlatform, response: Response) -> list[NoteVersion]:
    """公开版本日志，按客户端返回；刷新即读取最新发布记录，无需更新应用。"""
    response.headers["Cache-Control"] = "no-cache"
    try:
        return read_notes(platform)
    except NotesUnavailable:
        raise HTTPException(503, "更新日志暂不可用，请稍后重试") from None


@router.get("/releases/check", response_model=CheckResult)
def check(
    response: Response,
    platform: Platform,
    channel: Channel,
    build: Annotated[int, Query(ge=1, le=2147483647)],
) -> CheckResult:
    """只比较同平台同渠道的实际build；响应不缓存，便于撤回错误发行提示。"""
    response.headers["Cache-Control"] = "no-store"
    if (platform == "android") != (channel in {"direct", "play"}):
        raise HTTPException(422, {"code": "INVALID_RELEASE_CHANNEL", "message": "平台与发行渠道不匹配"})
    try:
        releases = read_releases()
    except ManifestUnavailable:
        raise HTTPException(
            503, {"code": "RELEASE_UNAVAILABLE", "message": "暂时无法检查更新，请稍后重试"}
        ) from None
    selected = next(
        (item for item in releases if item.platform == platform and item.channel == channel), None
    )
    return check_release(platform, channel, build, selected)
