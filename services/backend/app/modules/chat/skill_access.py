"""已发布技能与问答间的窄门面；模板不授予工具、模型或企业权限。

技能固定到企业明确选择的发布版本。版本与启停代次纳入执行快照，领取/外发/
终结时由公开能力门面重验。旧内置技能不访问新控制面表，保持已有数据兼容。
"""

from typing import Any
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.capability_admin.public import CapabilityAccess, CapabilityError
from .prompts import SKILLS, prompt_for


def resolve_prompt(
    session: Session,
    actor: Principal,
    skill_id: str,
    *,
    external: bool,
    context: bool,
) -> tuple[str, str, dict[str, Any] | None]:
    if skill_id in SKILLS:
        version, prompt = prompt_for(skill_id, external=external, context=context)
        return version, prompt, None
    parts = skill_id.split(":")
    if len(parts) != 3 or parts[0] != "capability" or not parts[2].isdigit():
        raise CapabilityError(422, "capability_invalid", "技能标识无效")
    snapshot = CapabilityAccess(session, actor).resolve_skill(parts[1], int(parts[2]))
    base_version, prompt = prompt_for("general", external=external, context=context)
    version = f"{base_version}/published:{snapshot['capability_id']}:{snapshot['revision']}:{snapshot['content_hash']}"
    return version, prompt + "\n平台已发布任务模板：\n" + snapshot["plain_prompt"], snapshot


def current_skill(session: Session, actor: Principal, snapshot: dict[str, Any]) -> bool:
    """失败关闭；数据库故障仍传播，不把不可用服务假装成有效授权。"""
    selected = snapshot.get("capability_skill")
    if selected is None:
        return not str(snapshot.get("skill_id", "")).startswith("capability:")
    try:
        CapabilityAccess(session, actor).validate_skill(selected)
        return True
    except CapabilityError:
        return False
