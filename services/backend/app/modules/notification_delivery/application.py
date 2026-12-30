"""设备与投递用例：调用者拥有事务，所有者锁先于投递行锁。

登记不代表收件，入队与站内提醒同事务。发送有单独领取/出站/终结三个边界；
事务外 SDK 只接通用信封。换令牌、退出、撤回和删源后旧意图不可复活。
"""

from collections.abc import Callable
from datetime import datetime, timedelta
import hashlib
from typing import Any, Protocol
from uuid import UUID

from app.modules.model_admin.vault import VaultUnavailable, seal, reveal
from .domain import DeliveryError, Envelope, Outcome, instant, now, require, retry_at
from .infrastructure import Repository


class Access(Protocol):
    def lock(self) -> None: ...
    def writable(self) -> None: ...
    def stamp(self) -> str: ...
    def available(self, notification_id: str) -> bool: ...


class Notifications:
    def __init__(
        self,
        store: Repository,
        access: Access,
        *,
        channels: tuple[str, ...] = (),
        clock: Callable[[], datetime] = now,
    ):
        self.store, self.access, self.channels, self.clock = store, access, channels, clock

    @staticmethod
    def device_view(row: dict[str, Any]) -> dict[str, Any]:
        return {
            key: row[key]
            for key in (
                "id",
                "installation_id",
                "platform",
                "channel",
                "status",
                "version",
                "created_at",
                "updated_at",
                "expires_at",
            )
        }

    @staticmethod
    def delivery_view(row: dict[str, Any]) -> dict[str, Any]:
        return {
            **{
                key: row[key]
                for key in (
                    "id",
                    "device_id",
                    "state",
                    "version",
                    "attempts",
                    "next_attempt_at",
                    "accepted_at",
                    "received_at",
                    "opened_at",
                    "reason",
                )
            },
            "receipt_evidence": "client_reported",
        }

    def devices(self) -> dict[str, Any]:
        self.expire_devices()
        rows = self.store.rows("Device", limit=65)
        return {"items": [self.device_view(row) for row in rows], "total": len(rows)}

    def expire_devices(self) -> int:
        """最多64安装记录；未有新情报也定期清除到期token，不靠发送触发清理。"""
        self.access.lock()
        expired = 0
        for row in self.store.rows("Device", status="active", limit=65):
            if instant(row["expires_at"]) <= self.clock():
                self._revoke(row)
                expired += 1
        return expired

    def register(
        self,
        installation_id: str,
        platform: str,
        channel: str,
        token: str,
        permission: bool,
        version: int = 0,
    ) -> dict[str, Any]:
        """仅显式系统授权后的设备令牌；限64个安装记录/10个活动设备。

        稳定安装号及CAS支持令牌轮换，完全相同的请求幂等。相同令牌的旧安装
        在本账号内先撤销，避免多次推送。无通道/密钥不退回明文或假登记。
        """
        self.access.lock()
        self.access.writable()
        require(platform in {"android", "ios"} and permission is True, "invalid_device", 422)
        require(channel in self.channels, "channel_unconfigured")
        try:
            installation_id = str(UUID(installation_id))
        except (ValueError, TypeError, AttributeError):
            raise DeliveryError("invalid_device", 422) from None
        require(
            isinstance(token, str)
            and 1 <= len(token) <= 4096
            and token == token.strip()
            and all(33 <= ord(c) <= 126 for c in token),
            "invalid_device",
            422,
        )
        fingerprint = hashlib.sha256(token.encode("utf-8")).hexdigest()
        rows = self.store.rows("Device", limit=65)
        existing = next((row for row in rows if row["installation_id"] == installation_id), None)
        if (
            existing
            and existing["status"] == "active"
            and instant(existing["expires_at"]) > self.clock()
            and existing["token_fingerprint"] == fingerprint
            and existing["platform"] == platform
            and existing["channel"] == channel
        ):
            # 重复请求不要求客户端已收到上一次响应，避免网络重试导致CAS冲突。
            return self.device_view(existing)
        require(existing is not None or len(rows) < 64, "device_limit")
        require(version == (existing["version"] if existing else 0), "version_conflict")
        try:
            encrypted = seal(token)
        except VaultUnavailable:
            raise DeliveryError("storage_unavailable", 503) from None
        for row in rows:
            if row["status"] == "active" and (
                row["id"] == (existing or {}).get("id") or row["token_fingerprint"] == fingerprint
            ):
                self._revoke(row)
        active = sum(
            row["status"] == "active"
            and instant(row["expires_at"]) > self.clock()
            and row["token_fingerprint"] != fingerprint
            and row["id"] != (existing or {}).get("id")
            for row in rows
        )
        require(active < 10, "device_limit")
        values = dict(
            platform=platform,
            channel=channel,
            token_ciphertext=encrypted,
            token_fingerprint=fingerprint,
            status="active",
            expires_at=self.clock() + timedelta(days=30),
            updated_at=self.clock(),
        )
        if existing:
            # _revoke已推进一代；再登记推进新代，任何旧发送许可都不能接管新token。
            current = self.store.get("Device", existing["id"])
            row = self.store.change("Device", existing["id"], version=current["version"] + 1, **values)
        else:
            row = self.store.add("Device", installation_id=installation_id, **values)
        return self.device_view(row)

    def _cancel(self, row: dict[str, Any], reason: str) -> None:
        if row["state"] == "cancelled":
            return
        if row["lease_id"]:
            attempt = self.store.get("Attempt", row["lease_id"])
            if attempt["state"] == "sending":
                self.store.change("Attempt", attempt["id"], state="unknown", updated_at=self.clock())
        self.store.change(
            "Delivery",
            row["id"],
            state="cancelled",
            reason=reason,
            lease_id=None,
            lease_until=None,
            next_attempt_at=None,
            version=row["version"] + 1,
            updated_at=self.clock(),
        )

    def _revoke(self, row: dict[str, Any]) -> None:
        if row["status"] == "revoked":
            return
        self.store.change(
            "Device",
            row["id"],
            status="revoked",
            token_ciphertext="",
            token_fingerprint="",
            version=row["version"] + 1,
            updated_at=self.clock(),
        )
        for identifier in self.store.all_deliveries(device_id=row["id"]):
            delivery = self.store.get("Delivery", identifier)
            self._cancel(delivery, "device_revoked")

    def revoke(self, identifier: str, version: int) -> dict[str, Any]:
        self.access.lock()
        row = self.store.get("Device", identifier)
        if row["status"] != "revoked":
            require(row["version"] == version, "version_conflict")
            self._revoke(row)
        return self.device_view(self.store.get("Device", identifier))

    def revoke_all(self) -> int:
        """退出/撤回同步清令牌，不删除账号和既有业务资料；注销维护复用此入口。"""
        self.access.lock()
        count = 0
        for row in self.store.rows("Device", limit=65):
            if row["status"] == "active":
                self._revoke(row)
                count += 1
        return count

    def enqueue(self, notification_id: str) -> int:
        """由受信站内发布调用，不能由HTTP任意ID触发，也不回补历史提醒。"""
        self.access.lock()
        stamp = self.access.stamp()
        if not stamp:
            return 0
        count = 0
        for device in self.store.rows("Device", status="active", limit=65):
            if instant(device["expires_at"]) <= self.clock():
                self._revoke(device)
                continue
            if self.store.rows("Delivery", notification_id=notification_id, device_id=device["id"]):
                continue
            self.store.add(
                "Delivery",
                notification_id=notification_id,
                device_id=device["id"],
                device_version=device["version"],
                authorization_stamp=stamp,
                next_attempt_at=self.clock(),
                expires_at=self.clock() + timedelta(days=7),
            )
            count += 1
        return count

    def valid(self, row: dict[str, Any]) -> bool:
        device = self.store.get("Device", row["device_id"])
        return bool(
            device["status"] == "active"
            and device["version"] == row["device_version"]
            and instant(device["expires_at"]) > self.clock()
            and instant(row["expires_at"]) > self.clock()
            and self.access.stamp() == row["authorization_stamp"]
            and self.access.available(row["notification_id"])
        )

    def clean(self) -> int:
        """本地定时复验全部状态，已受理也能显式标失效；不篡改历史收件事实。"""
        self.access.lock()
        count = 0
        for identifier in self.store.all_deliveries():
            row = self.store.get("Delivery", identifier)
            if row["state"] != "cancelled" and not self.valid(row):
                self._cancel(row, "authorization_changed")
                count += 1
        return count

    def deliveries(self, notification_id: str) -> dict[str, Any]:
        self.access.lock()
        rows = self.store.rows("Delivery", notification_id=notification_id, limit=65)
        for row in rows:
            if row["state"] != "cancelled" and not self.valid(row):
                self._cancel(row, "authorization_changed")
        rows = self.store.rows("Delivery", notification_id=notification_id, limit=65)
        return {"items": [self.delivery_view(row) for row in rows], "total": len(rows)}

    def prepare(self, identifier: str, available_channels: tuple[str, ...]) -> Envelope | None:
        """领取即提交sending；领取后崩溃无法证明未发，租约到期记unknown。

        无通道保持排队至TTL清理，既不增尝试次数也不伪造受理。待发送任务每轮
        有界扫描且只由数据库事实驱动，重复Celery唤醒不会双领。
        """
        self.access.lock()
        row = self.store.get("Delivery", identifier)
        at = self.clock()
        if row["state"] == "cancelled":
            return None
        if not self.valid(row):
            self._cancel(row, "authorization_changed")
            return None
        if row["state"] == "sending":
            if instant(row["lease_until"]) <= at:
                self.store.change("Attempt", row["lease_id"], state="unknown", updated_at=at)
                self.store.change(
                    "Delivery",
                    identifier,
                    state="unknown",
                    reason="lease_expired",
                    lease_until=None,
                    version=row["version"] + 1,
                    updated_at=at,
                )
            return None
        if row["state"] not in {"queued", "retry_wait"} or instant(row["next_attempt_at"]) > at:
            return None
        device = self.store.get("Device", row["device_id"])
        if device["channel"] not in available_channels:
            return None
        try:
            token = reveal(device["token_ciphertext"])
        except VaultUnavailable:
            # 本地存储失败未发送：不消耗外发尝试次数，等待受控配置修复。
            self.store.change(
                "Delivery",
                identifier,
                reason="storage_unavailable",
                next_attempt_at=at + timedelta(minutes=5),
                updated_at=at,
            )
            return None
        attempt = self.store.add("Attempt", delivery_id=identifier, number=row["attempts"] + 1)
        self.store.change(
            "Delivery",
            identifier,
            state="sending",
            attempts=row["attempts"] + 1,
            lease_id=attempt["id"],
            lease_until=at + timedelta(minutes=2),
            next_attempt_at=None,
            reason=None,
            version=row["version"] + 1,
            updated_at=at,
        )
        return Envelope(
            identifier, attempt["id"], row["notification_id"], device["id"], device["channel"], token
        )

    def authorize(self, envelope: Envelope) -> bool:
        """SDK发送前最后短事务校验；许可后撤回不能召回已在途的通用通知。"""
        self.access.lock()
        row = self.store.get("Delivery", envelope.delivery_id)
        if row["state"] != "sending" or row["lease_id"] != envelope.attempt_id:
            return False
        if row["received_at"] is not None or row["opened_at"] is not None:
            # 上一次发送的迟到收件可能恰好落在下一次领取与实际出站之间。
            # 不能因已领到新租约忽略收件证据；本次未发，旧受理仍是未知。
            self.store.change("Attempt", envelope.attempt_id, state="not_sent", updated_at=self.clock())
            self.store.change(
                "Delivery",
                row["id"],
                state="unknown",
                next_attempt_at=None,
                lease_until=None,
                reason="client_receipt",
                version=row["version"] + 1,
                updated_at=self.clock(),
            )
            return False
        if instant(row["lease_until"]) <= self.clock() or not self.valid(row):
            self._cancel(row, "authorization_changed")
            return False
        return True

    def finalize(self, envelope: Envelope, outcome: Outcome) -> None:
        """迟到/重复结果只匹配原租约；不复活取消，不把未知改成可重发。"""
        self.access.lock()
        row = self.store.get("Delivery", envelope.delivery_id)
        if row["state"] != "sending" or row["lease_id"] != envelope.attempt_id:
            return
        self.store.change("Attempt", envelope.attempt_id, state=outcome.state, updated_at=self.clock())
        if not self.valid(row):
            self._cancel(row, "authorization_changed")
            return
        retry = retry_at(row["attempts"], self.clock()) if outcome.state == "retryable" else None
        state = "retry_wait" if retry else "failed"
        if outcome.state == "accepted":
            state = "accepted"
        elif outcome.state == "unknown":
            state = "unknown"
        # 客户端已带原投递ID上报收到/打开，即使SDK返回明确拒收也不再重发。
        if row["received_at"] is not None or row["opened_at"] is not None:
            retry, state = None, "accepted" if outcome.state == "accepted" else "unknown"
        self.store.change(
            "Delivery",
            row["id"],
            state=state,
            next_attempt_at=retry,
            lease_until=None,
            accepted_at=self.clock() if outcome.state == "accepted" else row["accepted_at"],
            reason=None if state == "accepted" else outcome.state,
            version=row["version"] + 1,
            updated_at=self.clock(),
        )
        if outcome.state == "invalid_token":
            self._revoke(self.store.get("Device", row["device_id"]))

    def receipt(self, identifier: str, device_id: str, event_id: str, state: str) -> dict[str, Any]:
        """本人已发出意图的登录客户端回执，最多两类事实、单调且事件幂等。

        不能代写他人/其它设备，不能将排队通知伪报收件。opened不推定供应商
        受理或received时间；没有回执仍保留未知。非通道回调，没有匿名入口。
        """
        self.access.lock()
        self.access.writable()
        require(state in {"received", "opened"}, "invalid_receipt", 422)
        try:
            event_id = str(UUID(event_id))
        except (ValueError, TypeError, AttributeError):
            raise DeliveryError("invalid_receipt", 422) from None
        row = self.store.get("Delivery", identifier)
        require(row["device_id"] == device_id, "not_found", 404)
        attempts = self.store.rows("Attempt", delivery_id=identifier, limit=1)
        require(
            row["state"] in {"sending", "accepted", "unknown", "retry_wait", "failed"}
            and row["attempts"] > 0
            and attempts
            and self.valid(row),
            "receipt_unavailable",
        )
        existing = self.store.rows("ReceiptEvent", event_id=event_id)
        if existing:
            require(
                existing[0]["delivery_id"] == identifier
                and existing[0]["device_id"] == device_id
                and existing[0]["state"] == state,
                "idempotency_conflict",
            )
            return self.delivery_view(row)
        require(len(self.store.rows("ReceiptEvent", delivery_id=identifier, limit=65)) < 64, "receipt_limit")
        self.store.add(
            "ReceiptEvent", delivery_id=identifier, device_id=device_id, event_id=event_id, state=state
        )
        if not self.store.rows("Receipt", delivery_id=identifier, state=state):
            self.store.add(
                "Receipt", delivery_id=identifier, device_id=device_id, event_id=event_id, state=state
            )
        field = state + "_at"
        if row["state"] in {"retry_wait", "failed"}:
            # 同一真实发送的迟到回执可能晚于明确拒收结果。收件证据一旦存在
            # 就停止重发，保留通道受理未知而不是伪造accepted；queued且未发
            # 的记录仍被上方Attempt守卫拒绝。与领取共持本人锁，顺序无关。
            row = self.store.change(
                "Delivery",
                identifier,
                state="unknown",
                next_attempt_at=None,
                reason="client_receipt",
                version=row["version"] + 1,
                updated_at=self.clock(),
            )
        if row[field] is None:
            row = self.store.change(
                "Delivery",
                identifier,
                **{field: self.clock()},
                version=row["version"] + 1,
                updated_at=self.clock(),
            )
        return self.delivery_view(row)
