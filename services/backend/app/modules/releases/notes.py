"""版本日志公开读模型与文件适配。

日志与安装包升级清单独立：源码记录不等同于正式发行。每次请求读取完整文件，
运维可原子替换文件而无需重建客户端。此入口不读取账号或业务数据；文件不可用时
返回统一的暂不可用状态，客户端可重试，不影响工作区。
"""

import json
import os
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

NotesPlatform = Literal["android", "ios", "web", "wechat", "windows", "macos", "linux"]
NotesLevel = Literal["系统级", "模块级", "功能级", "优化级"]


class NoteEntry(BaseModel):
    """一个可检索的变化；前后端分别保留多条说明。"""

    model_config = ConfigDict(extra="forbid")
    date: date
    level: NotesLevel
    title: str = Field(min_length=1, max_length=200)
    front: list[str] = Field(max_length=20)
    back: list[str] = Field(max_length=20)
    date_note: str | None = Field(default=None, max_length=100)


class NoteVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=40)
    date: date
    status: str = Field(max_length=120)
    entries: list[NoteEntry] = Field(max_length=2000)


class NoteCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platforms: dict[NotesPlatform, list[NoteVersion]]


class NotesUnavailable(Exception):
    """日志文件缺失或内容不完整，调用方应提示重试。"""


def read_notes(platform: NotesPlatform) -> list[NoteVersion]:
    """读取同一份完整快照；限制文件大小，拒绝重复版本，避免返回半份日志。"""
    path = Path(os.getenv("QXB_RELEASE_NOTES_PATH", "/app/config/release-notes.json"))
    try:
        with path.open("rb") as stream:
            raw = stream.read(4_194_305)
        if len(raw) > 4_194_304:
            raise ValueError("notes too large")
        catalog = NoteCatalog.model_validate(json.loads(raw.decode("utf-8")))
        versions = catalog.platforms[platform]
        if len({v.version for v in versions}) != len(versions):
            raise ValueError("duplicate version")
        return sorted(versions, key=lambda v: v.date, reverse=True)
    except (OSError, ValueError, KeyError, UnicodeError, RecursionError) as exc:
        raise NotesUnavailable from exc
