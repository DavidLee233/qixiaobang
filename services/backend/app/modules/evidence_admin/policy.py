"""平台配置可收紧部署策略，不能新增协议、接收地址或授权。此处不联网。"""

import os
from pathlib import Path
from typing import Literal

from app.modules.model_admin.vault import VaultUnavailable, cipher
from app.modules.task_execution.domain import ExecutionError
from app.providers.adapters.evidence_http import safe_host
from app.providers.adapters.external_ocr import ENDPOINT as OCR_ENDPOINT

from .catalog import Target, resolve
from .schemas import Kind, Options

ADAPTERS: dict[Kind, Literal["bocha_v1", "public_web", "mineru_v4", "ocr_json_v1"]] = {
    "ocr": "ocr_json_v1",
    "search": "bocha_v1",
    "web": "public_web",
    "document": "mineru_v4",
}
ENDPOINTS = {
    "ocr": OCR_ENDPOINT,
    "search": "https://api.bocha.cn/v1/web-search",
    "web": "",
    "document": "https://mineru.net/api/v4",
}
KEY_FILES = {"search": "QXB_BOCHA_KEY_FILE", "document": "QXB_MINERU_KEY_FILE", "ocr": "QXB_OCR_KEY_FILE"}


def storage_ready() -> bool:
    """只验证主密钥形状，不能据此保证既有密文可解或上游账号有效。"""
    try:
        cipher()
        return True
    except VaultUnavailable:
        return False


def key_present(kind: Kind) -> bool:
    """部署来源只回布尔值。不能让管理员 HTTP 指定路径，也不在列表中读取凭据。"""
    try:
        return kind in KEY_FILES and Path(os.getenv(KEY_FILES[kind], "")).is_file()
    except (OSError, ValueError):
        return False


def deployment_hosts(name: str) -> tuple[str, ...]:
    """整组无效即禁用，避免坏域名或缺失名单被解释为可访问任意网页。"""
    hosts = tuple(dict.fromkeys(x.strip().lower() for x in os.getenv(name, "").split(",") if x.strip()))
    if len(hosts) > 20 or any(
        not safe_host(h) or h == "home.arpa" or h.endswith(".home.arpa") for h in hosts
    ):
        return ()
    return hosts


def validate(kind: Kind, options: Options) -> Target | None:
    """保存、发布及运行时复核同一允许名单。网页只能选子集，不继承搜索密钥。"""
    target = resolve(kind, options.provider) if options.provider else None
    if target and options.credential != "vault":
        # 兼容网关与内置协议相同也不代表它有权收到内置服务的挂载 Key。
        raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
    if kind == "ocr":
        # 每个发布版只指向一个收件人。挂载 Key 固定给名单首项，避免选另一家
        # 服务时沿用上一家的令牌；多域名切换需重新提供独立的保险库凭据。
        allowed = deployment_hosts("QXB_OCR_HOSTS")
        if options.credential == "none" or options.daily_scans != 24:
            raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
        if (
            len(options.hosts) != 1
            or options.hosts[0] not in allowed
            or (options.credential == "deployment" and options.hosts[0] != allowed[0])
        ):
            raise ExecutionError("EVIDENCE_HOSTS_INVALID", 422)
    elif kind == "web":
        if options.credential != "none":
            raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
        allowed = deployment_hosts("QXB_EVIDENCE_WEB_HOSTS")
        if (
            not options.hosts
            or len(options.hosts) != len(set(options.hosts))
            or not set(options.hosts) <= set(allowed)
        ):
            raise ExecutionError("EVIDENCE_HOSTS_INVALID", 422)
    elif options.hosts or options.credential == "none" or (kind == "document" and options.daily_scans != 24):
        raise ExecutionError("EVIDENCE_CONFIG_INVALID", 422)
    return target
