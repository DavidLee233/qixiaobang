"""只读清单适配器。每次检查读取一个有界UTF-8文件，不访问URL或开放写接口。

运维应以临时文件+原子替换发布，容器只读挂载整个config目录；更新失败返回
稳定503且不泄露路径/清单。客户端失败时保留当前工作，不持久化强制更新锁。
"""

import ipaddress
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from pydantic import TypeAdapter
from app.modules.releases.schemas import Release


class ManifestUnavailable(Exception):
    """错误清单不得降级为带有不可信链接的升级提示。"""


def validate_url(release: Release, direct_hosts: set[str]) -> None:
    """链接仅用于外部渠道入口，不作为下载/签名证明；逐渠道校验精确主机。

    直发渠道须另配独立允许名单；HTTPS本身不能证明APK可信，同签名、哈希与
    系统安装确认仍需后续发行验收。这里不接受凭据、非标准端口或重定向代理。
    """
    url = urlsplit(release.update_url)
    host = url.hostname or ""
    if (
        url.scheme != "https"
        or url.username is not None
        or url.password is not None
        or url.port not in {None, 443}
        or "\\" in release.update_url
        or url.fragment
        or any(character.isspace() or ord(character) < 32 for character in release.update_url)
    ):
        raise ValueError("invalid update URL")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("literal IP not supported")
    allowed = {
        "direct": direct_hosts,
        "play": {"play.google.com"},
        "app_store": {"apps.apple.com"},
        "testflight": {"testflight.apple.com"},
    }[release.channel]
    if host not in allowed or "." not in host or host.endswith((".local", ".localhost")):
        raise ValueError("unapproved update host")
    if release.channel == "play":
        query = parse_qs(url.query, keep_blank_values=True)
        package = query.get("id", [])
        if (
            url.path != "/store/apps/details"
            or set(query) != {"id"}
            or len(package) != 1
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", package[0])
        ):
            raise ValueError("invalid Play destination")
    if release.channel == "app_store" and (
        url.query or not re.fullmatch(r"/(?:[a-zA-Z]{2}/)?app/(?:[^/]+/)?id[0-9]+", url.path)
    ):
        raise ValueError("invalid App Store destination")
    if release.channel == "testflight" and (url.query or not re.fullmatch(r"/join/[a-zA-Z0-9]{8}", url.path)):
        raise ValueError("invalid TestFlight destination")
    if release.channel == "direct" and (
        url.query or url.path.lower().endswith((".apk", ".aab", ".ipa", ".zip", ".dart", ".js"))
    ):
        raise ValueError("direct channel requires a landing page")


def read_releases() -> list[Release]:
    """未配置路径返回空；显式路径缺失/非法返回失败，避免误报已是最新版。

    文件上限64KiB、最多四个唯一渠道；整份验证后返回，不使用部分有效内容。
    读操作没有事务或重试副作用，公开接口不查询租户信息。
    """
    configured = os.environ.get("QXB_RELEASE_MANIFEST", "").strip()
    if not configured:
        return []
    try:
        with Path(configured).open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("manifest too large")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, list) or len(data) > 4:
            raise ValueError("invalid manifest list")
        releases = TypeAdapter(list[Release]).validate_python(data)
        hosts = {
            value.strip().lower()
            for value in os.getenv("QXB_UPDATE_DIRECT_HOSTS", "").split(",")
            if value.strip()
        }
        keys = set()
        for release in releases:
            key = (release.platform, release.channel)
            if key in keys:
                raise ValueError("duplicate channel")
            keys.add(key)
            validate_url(release, hosts)
        return releases
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        raise ManifestUnavailable from exc
