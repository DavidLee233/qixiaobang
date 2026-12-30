"""身份模块公开门面；保留迁移和跨模块适配器的稳定导入路径。

新实现分别放在 modules/identity 的 DTO、应用、模型和 HTTP 适配层。
不在本门面增加路由或持久化规则，避免单文件继续膨胀。
"""

from app.modules.identity.application import (
    authenticate,
    deactivate_user,
    revoke_user_sessions,
    delete_account,
    digest,
    now,
    maintenance_subjects,
    processing_identity_active,
)
from app.modules.identity.models import User, LoginSession, Invite
from app.modules.identity.interfaces import router

__all__ = [
    "authenticate",
    "deactivate_user",
    "revoke_user_sessions",
    "delete_account",
    "digest",
    "now",
    "maintenance_subjects",
    "processing_identity_active",
    "User",
    "LoginSession",
    "Invite",
    "router",
]
