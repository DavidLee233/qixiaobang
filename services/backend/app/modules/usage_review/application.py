"""管理员核对结案事务：身份→目标锁→版本→用量/账本→不可变回执，一次提交。

没有厂商请求、自动重试或凭时间推断零费用。核对依赖运营人员持有的供方依据，
应用不会将人工填写冒充自动验证；缺少依据必须保留 review 而不是草率释放。
"""

import hashlib
import json
from typing import Any
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.chat.domain import require
from app.modules.chat.review_access import ReviewAccess, owner_scope
from app.modules.model_admin.config import operator_ids
from .infrastructure import Repository, public_receipt
from .models import UsageResolution
from .schemas import ResolutionInput


class UsageReview:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor
        # 应用层再次验证，不能只依赖页面入口或某条路由的依赖。
        require(actor.user_id in operator_ids(), 403, "PLATFORM_ADMIN_REQUIRED", "仅平台运营管理员可核对用量")
        self.store, self.chat = Repository(session), ReviewAccess(session)

    def pending(self, offset: int, limit: int) -> dict[str, Any]:
        return {"items": self.chat.pending(offset, limit), "offset": offset, "limit": limit}

    def details(self, run_id: str) -> dict[str, Any]:
        target = self.chat.target(run_id)
        with owner_scope(self.session, target):
            return self.chat.details(target, run_id)

    def history(self, offset: int, limit: int) -> dict[str, Any]:
        return {"items": self.store.history(offset, limit), "offset": offset, "limit": limit}

    def resolve(self, run_id: str, key: str, values: ResolutionInput) -> dict[str, Any]:
        fingerprint = hashlib.sha256(
            json.dumps({"run_id": run_id, **values.model_dump()}, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        target = self.chat.target(run_id)
        with owner_scope(self.session, target):
            self.chat.lock_owner(target)
            old = self.store.existing(run_id, self.actor.user_id, key)
            if old:
                require(
                    old.run_id == run_id
                    and old.operator_id == self.actor.user_id
                    and old.request_key == key
                    and old.fingerprint == fingerprint,
                    409,
                    "USAGE_REVIEW_IDEMPOTENCY_CONFLICT",
                    "结案请求已存在，请刷新后核对回执",
                )
                return public_receipt(old)
            result = self.chat.close(
                target, run_id, values.version, values.action, values.input_tokens, values.output_tokens
            )
            return self.store.add(
                UsageResolution(
                    run_id=run_id,
                    operator_id=self.actor.user_id,
                    request_key=key,
                    fingerprint=fingerprint,
                    receipt={
                        **result,
                        "action": values.action,
                        "evidence_ref": values.evidence_ref,
                        "reason": values.reason,
                    },
                )
            )
