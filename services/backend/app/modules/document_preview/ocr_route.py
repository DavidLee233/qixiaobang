"""外部 OCR 的授权边界。平台发布仅声明可用，不能代替本人逐文件确认。

候选摘要用于比较用户看到的收件人、文件、主体和授权代次，不是登录凭据。
每次均从可信环境和发布版重新构建，客户端不能指定 URL、服务密钥或页范围。
"""

from dataclasses import dataclass, field
from hashlib import sha256
import json
import os

from sqlalchemy.orm import Session

from app.core import Principal
from app.modules.evidence_admin.public import Route, deployment_stamp, file_generation, published
from app.providers.adapters.external_ocr import EXTERNAL_OCR_VERSION
from app.providers.common import ErrorCode, ProviderError


@dataclass(frozen=True)
class Recipient:
    route: Route
    token: str
    path: str = field(repr=False)

    @property
    def host(self) -> str:
        return self.route.hosts[0]

    def credential(self) -> str:
        """仅在 worker 使用，读取长度有界；调用前需再次核对文件代次和发布版。"""
        if self.route.encrypted:
            return self.route.credential()
        try:
            with open(self.path, "rb") as source:
                raw = source.read(4097)
            value = raw.strip()
            if len(raw) <= 4096 and value and all(33 <= c <= 126 for c in value):
                return value.decode("ascii")
        except (OSError, ValueError):
            pass
        raise ProviderError(ErrorCode.NOT_CONFIGURED)


def recipient(session: Session, actor: Principal, file_id: str, permission: str) -> Recipient | None:
    """默认关闭，部署按企业精确列举。零版或错误配置不得沿用其他资料能力。"""
    if (
        os.getenv("QXB_OCR_ENABLED") != "1"
        or not actor.tenant_id
        or actor.tenant_id not in {part.strip() for part in os.getenv("QXB_OCR_TENANTS", "").split(",")}
    ):
        return None
    route = published(session, ("ocr",))["ocr"]
    if not route.enabled or route.version <= 0 or len(route.hosts) != 1:
        return None
    path = "" if route.encrypted else os.getenv("QXB_OCR_KEY_FILE", "")
    if not route.encrypted and file_generation(path) is None:
        return None
    stamp = deployment_stamp(route, path, route.hosts, route.runs)
    parts = (EXTERNAL_OCR_VERSION, actor.tenant_id, actor.user_id, file_id, permission, stamp)
    return Recipient(route, sha256(json.dumps(parts).encode()).hexdigest(), path)
