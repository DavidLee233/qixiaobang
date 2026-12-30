"""受信通道端口；真实 SDK 接入须另行选型与授权，不由请求指定 URL。"""

from typing import Protocol
from .domain import Envelope, Outcome


class Channel(Protocol):
    def send(self, envelope: Envelope) -> Outcome:
        """事务外有界发送；必须关闭 SDK 自动重试，只返回经核对的标准结果。"""
        ...
