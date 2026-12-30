"""验证码投递端口。只接受服务端选中的配置；无代理、无重定向、无自动重试。

按厂商 SendSms 文档构建 HTTPS 请求。尤其阿里云请求参数含验证码，
不使用会记录完整 URL 的 HTTP 日志中间件，也不保存原始响应和异常。
"""

import hashlib
import hmac
import json
import os
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from .verification_email import verification_email
from http.client import HTTPSConnection
from urllib.parse import quote, urlencode


@dataclass(frozen=True, repr=False)
class Route:
    vendor: str
    signature: str
    template: str
    app_id: str
    key_id: str
    secret: str


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _mac(key: bytes, value: str) -> bytes:
    return hmac.digest(key, value.encode(), "sha256")


def _post(host: str, path: str, headers: dict[str, str], payload: bytes) -> dict[str, object]:
    connection = HTTPSConnection(host, timeout=5, context=ssl.create_default_context())
    try:
        connection.request("POST", path, body=payload, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            return {}
        value = json.loads(response.read(65537))
        return value if isinstance(value, dict) else {}
    finally:
        connection.close()


def _aliyun(route: Route, target: str, code: str, when: datetime) -> bool:
    # ACS3：查询参数排序后只编码一次，签名与线上 URL 使用同一串字节。
    host = "dysmsapi.aliyuncs.com"
    query = urlencode(
        sorted(
            {
                "PhoneNumbers": target[3:],
                "SignName": route.signature,
                "TemplateCode": route.template,
                "TemplateParam": json.dumps({"code": code}, separators=(",", ":")),
            }.items()
        ),
        quote_via=quote,
    )
    headers = {
        "host": host,
        "x-acs-action": "SendSms",
        "x-acs-date": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "x-acs-version": "2017-05-25",
        "x-acs-signature-nonce": str(uuid.uuid4()),
        "x-acs-content-sha256": _hash(""),
    }
    signed = ";".join(sorted(headers))
    canonical = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers))
    request = f"POST\n/\n{query}\n{canonical}\n{signed}\n" + _hash("")
    signature = _mac(route.secret.encode(), "ACS3-HMAC-SHA256\n" + _hash(request)).hex()
    headers["Authorization"] = (
        f"ACS3-HMAC-SHA256 Credential={route.key_id},SignedHeaders={signed},Signature={signature}"
    )
    return _post(host, "/?" + query, headers, b"").get("Code") == "OK"


def _tencent(route: Route, target: str, code: str, when: datetime) -> bool:
    # TC3：模板变量按序传入，逐号码检查结果；HTTP 200 本身不是投递成功。
    host = "sms.tencentcloudapi.com"
    body = json.dumps(
        {
            "PhoneNumberSet": [target],
            "SmsSdkAppId": route.app_id,
            "SignName": route.signature,
            "TemplateId": route.template,
            "TemplateParamSet": [code],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    timestamp = str(int(when.timestamp()))
    day = when.strftime("%Y-%m-%d")
    scope = day + "/sms/tc3_request"
    mime = "application/json; charset=utf-8"
    signed = "content-type;host"
    request = f"POST\n/\n\ncontent-type:{mime}\nhost:{host}\n\n{signed}\n" + _hash(body)
    k = _mac(_mac(_mac(("TC3" + route.secret).encode(), day), "sms"), "tc3_request")
    signature = _mac(k, f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n" + _hash(request)).hex()
    headers = {
        "host": host,
        "content-type": mime,
        "X-TC-Action": "SendSms",
        "X-TC-Version": "2021-01-11",
        "X-TC-Timestamp": timestamp,
        "X-TC-Region": "ap-guangzhou",
        "Authorization": f"TC3-HMAC-SHA256 Credential={route.key_id}/{scope}, SignedHeaders={signed}, Signature={signature}",
    }
    value = _post(host, "/", headers, body.encode()).get("Response")
    states = value.get("SendStatusSet") if isinstance(value, dict) and "Error" not in value else None
    return bool(
        isinstance(states, list)
        and len(states) == 1
        and isinstance(states[0], dict)
        and states[0].get("Code") == "Ok"
    )


def smtp_host() -> str:
    return os.environ.get("QXB_AUTH_SMTP_HOST", "").strip().lower()


def deliver(route: Route, target: str, purpose: str, code: str) -> bool:
    """唯一真实出口。测试通过替换这个端口收集虚构收件箱，不提供 HTTP 调试取码。"""
    if os.getenv("QXB_AUTH_LIVE") != "1":
        return False
    try:
        when = datetime.now(timezone.utc)
        if route.vendor == "aliyun":
            return _aliyun(route, target, code, when)
        if route.vendor == "tencent":
            return _tencent(route, target, code, when)
        if route.vendor != "smtp" or not smtp_host():
            return False
        message = verification_email(route.signature, target, purpose, code)
        with smtplib.SMTP_SSL(smtp_host(), 465, timeout=6, context=ssl.create_default_context()) as server:
            server.login(route.key_id, route.secret)
            return not server.send_message(message)
    except Exception:
        # 网络超时或回执格式未知时不重放，也不记录可能含手机号/验证码的异常。
        return False
