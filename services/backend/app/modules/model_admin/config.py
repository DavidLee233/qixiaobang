"""平台身份与出站目标边界，默认所有管理权限和实际调用均关闭。"""

import ipaddress
import os
from urllib.parse import urlsplit


def operator_ids() -> set[str]:
    """只由部署者配置用户UUID；企业admin角色不能自行授予平台运营权限。"""
    return {value.strip() for value in os.getenv("QXB_PLATFORM_ADMIN_IDS", "").split(",") if value.strip()}


def allowed_hosts() -> frozenset[str]:
    return frozenset(
        value.strip().lower()
        for value in os.getenv("QXB_MODEL_ALLOWED_HOSTS", "").split(",")
        if value.strip()
    )


def live_enabled() -> bool:
    """开关仅允许受控诊断；不会启用业务问答、自动路由或后台压测。"""
    return os.getenv("QXB_MODEL_LIVE_TESTS", "0") == "1"


def validate_base_url(value: str) -> str:
    """保存配置只校验形状/允许名单，不做DNS探测或携带Key的试请求。

    真实调用适配器还必须校验并钉住公网DNS目标、禁代理和重定向；此处
    允许名单不能代替连接时边界。HTTPS链路/证书由成熟HTTP/TLS库验证。
    """
    url = urlsplit(value)
    host = url.hostname or ""
    if (
        url.scheme != "https"
        or url.port not in {None, 443}
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or host not in allowed_hosts()
        or "." not in host
        or host.endswith((".local", ".localhost"))
        or "\\" in value
        or any(c.isspace() or ord(c) < 32 for c in value)
        or any(part in {".", ".."} for part in url.path.split("/"))
    ):
        raise ValueError("unapproved model endpoint")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return value.rstrip("/")
    raise ValueError("literal IP endpoint is not supported")
