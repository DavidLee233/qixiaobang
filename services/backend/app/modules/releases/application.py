"""纯发行判断：不接触用户、数据库、网络、支付或消息推送。

同一发行渠道仅比较整数build。required是升级提示级别，不是API访问封禁；
后续如启用兼容性拦截，必须独立设计服务端协议和救援入口。
"""

from typing import Literal
from app.modules.releases.schemas import Channel, CheckResult, Platform, Release

LiteralStatus = Literal["current", "optional", "required", "unconfigured"]


def check_release(platform: Platform, channel: Channel, build: int, release: Release | None) -> CheckResult:
    """缺少已发布清单时明确未配置，不能把本机开发版本伪装成最新发行版。"""
    status: LiteralStatus = "unconfigured"
    if release is not None:
        status = "current"
        if build < release.minimum_build:
            status = "required"
        elif build < release.latest_build:
            status = "optional"
    return CheckResult(
        platform=platform,
        channel=channel,
        current_build=build,
        latest_build=release.latest_build if release else None,
        latest_version=release.latest_version if release else None,
        minimum_build=release.minimum_build if release else None,
        status=status,
        release_notes=release.release_notes if release else "当前渠道尚未发布更新",
        update_url=release.update_url if release else None,
    )
