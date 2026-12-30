"""SQLAlchemy 适配器：本模块专属 RLS 上下文、租户过滤和聚合锁。

不接触其它业务表，不提供网络/进程入口。所有写操作仅 flush，由请求事务负责
提交及失败回滚。PG 咨询锁保护不存在的首条企业配置和同事务快照，目录行锁再
刷新 ORM 缓存；SQLite 仅供功能测试，不能证明真实并发或 RLS 行为。
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from typing import Any
from sqlalchemy import and_, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core import Principal
from app.modules.model_admin.config import operator_ids
from .domain import CapabilityError, require
from .models import Capability, CapabilityAudit, CapabilityRevision, CapabilitySetting, now
from .ports import Row


def mapping(row: Any) -> Row:
    """将 ORM 复制为白名单列映射，统一 SQLite 重读丢失时区后的 UTC 表示。"""
    result: Row = {}
    for column in row.__table__.columns:
        value = getattr(row, column.name)
        if isinstance(value, datetime):
            value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
            value = value.astimezone(timezone.utc).isoformat()
        result[column.name] = value
    return result


def content_hash(content: Row) -> str:
    """固定 JSON 序列化用于内部快照一致性，不将哈希当作权限凭证。"""
    return hashlib.sha256(
        json.dumps(
            content, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


class Repository:
    def __init__(self, session: Session, actor: Principal):
        self.session, self.actor = session, actor

    def platform_allowed(self) -> bool:
        return self.actor.user_id in operator_ids()

    @contextmanager
    def platform_scope(self) -> Iterator[None]:
        """仅提升本模块权限；每次检查部署名单并在 finally 恢复原设置。

        flush 在作用域内完成，避免离开提升上下文后才触发 ORM 写入。事务失败后
        交由调用方回滚，不再用恢复 SQL 掩盖原始异常；SET LOCAL 不泄露到连接池。
        """
        require(self.platform_allowed(), 403, "PLATFORM_ADMIN_REQUIRED", "仅平台运营管理员可操作")
        pg = self.session.get_bind().dialect.name == "postgresql"
        previous = (
            self.session.scalar(text("SELECT current_setting('qxb.capability_admin',true)")) if pg else None
        )
        if pg:
            self.session.execute(text("SELECT set_config('qxb.capability_admin','true',true)"))
        try:
            yield
        finally:
            if pg and self.session.is_active:
                self.session.execute(
                    text("SELECT set_config('qxb.capability_admin',:previous,true)"),
                    {"previous": previous or ""},
                )

    def lock(self, capability_id: str, *, shared: bool = False) -> None:
        """先咨询锁后目录行锁；固定单聚合锁序，不锁既有业务表。

        共享咨询锁不要求成员拥有目录 UPDATE RLS 权限。所有控制面写操作与企业
        首次配置用同一个排他锁，避免空行无法锁定导致唯一键竞争。哈希碰撞最多
        让无关聚合串行，不影响权限；锁在事务提交/回滚时自动释放。
        """
        if self.session.get_bind().dialect.name == "postgresql":
            function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
            self.session.execute(
                text(f"SELECT {function}(hashtextextended(:key, 0))"),
                {"key": f"capability-admin:{capability_id}"},
            )
        if not shared and self.platform_allowed():
            with self.platform_scope():
                self.session.scalar(
                    select(Capability)
                    .where(Capability.id == capability_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )

    def _catalog(self, capability_id: str) -> Capability:
        row = self.session.scalar(
            select(Capability).where(Capability.id == capability_id).execution_options(populate_existing=True)
        )
        require(row is not None, 404, "capability_not_found", "能力不存在或不可访问")
        assert row is not None
        return row

    def _revision(self, capability_id: str, revision: int) -> CapabilityRevision:
        row = self.session.scalar(
            select(CapabilityRevision)
            .where(CapabilityRevision.capability_id == capability_id, CapabilityRevision.revision == revision)
            .execution_options(populate_existing=True)
        )
        require(row is not None, 404, "capability_revision_not_found", "能力版本不存在或不可访问")
        assert row is not None
        return row

    def get(self, kind: str, capability_id: str, *, platform: bool = False) -> Row:
        if platform:
            with self.platform_scope():
                row = self._catalog(capability_id)
                require(row.kind == kind, 404, "capability_not_found", "能力不存在或不可访问")
                return mapping(row)
        row = self._catalog(capability_id)
        require(
            row.kind == kind and row.active_revision is not None,
            404,
            "capability_not_found",
            "能力不存在或不可访问",
        )
        return mapping(row)

    def revision(self, capability_id: str, revision: int, *, platform: bool = False) -> Row:
        if platform:
            with self.platform_scope():
                row = self._revision(capability_id, revision)
                return mapping(row)
        row = self._revision(capability_id, revision)
        require(
            row.state in {"published", "approved"},
            404,
            "capability_revision_not_found",
            "能力版本不存在或不可访问",
        )
        return mapping(row)

    def catalog(
        self, kind: str, page: int, page_size: int, *, platform: bool = False, company: bool = False
    ) -> Row:
        if platform:
            with self.platform_scope():
                filters = [Capability.kind == kind]
                total = self.session.scalar(select(func.count()).select_from(Capability).where(*filters)) or 0
                rows = self.session.scalars(
                    select(Capability)
                    .where(*filters)
                    .order_by(Capability.created_at.desc(), Capability.id)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                    .execution_options(populate_existing=True)
                )
                return {
                    "items": [mapping(row) for row in rows],
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                }
        # 在 SQL 中限制企业与已发布/批准的选择，成员端不扫描未启用项。
        joined = (
            select(Capability, CapabilitySetting)
            .outerjoin(
                CapabilitySetting,
                and_(
                    CapabilitySetting.capability_id == Capability.id,
                    CapabilitySetting.tenant_id == self.actor.tenant_id,
                ),
            )
            .outerjoin(
                CapabilityRevision,
                and_(
                    CapabilityRevision.capability_id == Capability.id,
                    CapabilityRevision.revision == CapabilitySetting.selected_revision,
                ),
            )
        )
        filters = [Capability.kind == kind, Capability.active_revision.is_not(None)]
        if not company:
            filters.extend(
                [
                    Capability.status == ("published" if kind == "skill" else "approved"),
                    CapabilitySetting.enabled.is_(True),
                    CapabilityRevision.state == ("published" if kind == "skill" else "approved"),
                ]
            )
        joined = joined.where(*filters)
        total = self.session.scalar(select(func.count()).select_from(joined.subquery())) or 0
        joined_rows = self.session.execute(
            joined.order_by(Capability.created_at.desc(), Capability.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
            .execution_options(populate_existing=True)
        )
        items: list[Row] = []
        for entry, setting in joined_rows:
            enabled = bool(setting and setting.enabled)
            available = enabled and entry.status == ("published" if kind == "skill" else "approved")
            # FK 限定能力/版本对应，版本已发布后永不退回草稿；平台停用由根状态控制。
            item = {
                **mapping(entry),
                "enabled": enabled,
                "selected_revision": setting.selected_revision if setting else None,
                "setting_version": setting.version if setting else 0,
                "available": available,
            }
            if kind == "mcp":
                item["execution_enabled"] = False
            items.append(item)
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    def versions(self, capability_id: str, page: int, page_size: int) -> Row:
        with self.platform_scope():
            root = self._catalog(capability_id)
            filters = [CapabilityRevision.capability_id == capability_id]
            total = (
                self.session.scalar(select(func.count()).select_from(CapabilityRevision).where(*filters)) or 0
            )
            rows = self.session.scalars(
                select(CapabilityRevision)
                .where(*filters)
                .order_by(CapabilityRevision.revision.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .execution_options(populate_existing=True)
            )
            return {
                "items": [{**mapping(row), "catalog_version": root.version} for row in rows],
                "total": total,
                "page": page,
                "page_size": page_size,
            }

    def _audit(
        self, root: Capability, action: str, revision: int | None, reason: str = "", *, company: bool = False
    ) -> None:
        self.session.add(
            CapabilityAudit(
                capability_id=root.id,
                revision=revision,
                actor_id=self.actor.user_id,
                action=action,
                reason=reason,
                tenant_id=self.actor.tenant_id if company else "",
            )
        )

    def _bump(self, root: Capability) -> None:
        root.version += 1
        root.updated_by, root.updated_at = self.actor.user_id, now()

    def create(self, kind: str, slug: str, title: str, description: str, content: Row) -> Row:
        with self.platform_scope():
            root = Capability(
                kind=kind,
                slug=slug,
                title=title,
                description=description,
                created_by=self.actor.user_id,
                updated_by=self.actor.user_id,
            )
            self.session.add(root)
            try:
                self.session.flush()
            except IntegrityError as exc:
                # 必须继续抛出以回滚事务，不在失败 session 上继续工作或记录伪成功。
                raise CapabilityError(409, "capability_slug_conflict", "同类目录标识已存在") from exc
            self.session.add(
                CapabilityRevision(
                    capability_id=root.id,
                    revision=1,
                    content=content,
                    author_id=self.actor.user_id,
                    content_hash=content_hash(content),
                )
            )
            self._audit(root, "created", 1)
            self.session.flush()
            return mapping(root)

    def save_draft(self, capability_id: str, content: Row, revision: int | None) -> Row:
        with self.platform_scope():
            root = self._catalog(capability_id)
            if revision is None:
                root.latest_revision += 1
                target = CapabilityRevision(
                    capability_id=root.id,
                    revision=root.latest_revision,
                    content=content,
                    author_id=self.actor.user_id,
                    content_hash=content_hash(content),
                )
                self.session.add(target)
                action = "draft_created"
            else:
                target = self._revision(root.id, revision)
                target.content, target.content_hash = content, content_hash(content)
                # 草稿最后编辑者是最终发布正文作者；每次改动有独立操作者审计。
                target.author_id = self.actor.user_id
                action = "draft_edited"
            self._bump(root)
            self._audit(root, action, target.revision)
            self.session.flush()
            return {**mapping(target), "catalog_version": root.version}

    def transition(self, capability_id: str, revision: int, state: str, reason: str) -> Row:
        with self.platform_scope():
            root, target = self._catalog(capability_id), self._revision(capability_id, revision)
            target.state = state
            if state in {"approved", "rejected"}:
                target.reviewed_by, target.review_reason = self.actor.user_id, reason
            if state in {"published", "approved"}:
                target.published_at = target.published_at or now()
                root.active_revision, root.status = revision, state
            self._bump(root)
            self._audit(root, state, revision, reason)
            self.session.flush()
            return mapping(root)

    def disable(self, capability_id: str, reason: str) -> Row:
        with self.platform_scope():
            root = self._catalog(capability_id)
            root.status = "disabled"
            root.revocation_version += 1
            self._bump(root)
            self._audit(root, "disabled", root.active_revision, reason)
            self.session.flush()
            return mapping(root)

    def setting(self, capability_id: str) -> Row | None:
        row = self.session.scalar(
            select(CapabilitySetting)
            .where(
                CapabilitySetting.tenant_id == self.actor.tenant_id,
                CapabilitySetting.capability_id == capability_id,
            )
            .execution_options(populate_existing=True)
        )
        return mapping(row) if row else None

    def save_setting(self, capability_id: str, enabled: bool, revision: int | None) -> Row:
        require(self.actor.role == "admin", 403, "COMPANY_ADMIN_REQUIRED", "仅本企业管理员可操作")
        target = self.session.scalar(
            select(CapabilitySetting)
            .where(
                CapabilitySetting.tenant_id == self.actor.tenant_id,
                CapabilitySetting.capability_id == capability_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if target is None:
            target = CapabilitySetting(
                tenant_id=self.actor.tenant_id,
                capability_id=capability_id,
                selected_revision=revision,
                enabled=enabled,
                updated_by=self.actor.user_id,
            )
            self.session.add(target)
        else:
            target.selected_revision, target.enabled = revision, enabled
            target.version += 1
            target.updated_by, target.updated_at = self.actor.user_id, now()
        self._audit(
            self._catalog(capability_id),
            "company_enabled" if enabled else "company_disabled",
            revision,
            company=True,
        )
        self.session.flush()
        return {**mapping(target), "execution_enabled": False}

    def audits(self, page: int, page_size: int) -> Row:
        with self.platform_scope():
            total = self.session.scalar(select(func.count()).select_from(CapabilityAudit)) or 0
            rows = self.session.scalars(
                select(CapabilityAudit)
                .order_by(CapabilityAudit.created_at.desc(), CapabilityAudit.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            return {
                "items": [mapping(row) for row in rows],
                "total": total,
                "page": page,
                "page_size": page_size,
            }
