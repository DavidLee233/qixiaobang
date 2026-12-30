import 'package:flutter/foundation.dart';

import '../../core/remote_notifications.dart';
import 'notification_push_repository.dart';

/// 页面状态不含 token。每次读前清缓存；失败、身份变化和离页拒绝迟到结果。
/// 写操作串行且不自动重放，版本冲突/网络未知后只重新查询，要求本人核对。
class NotificationPushModel extends ChangeNotifier {
  final NotificationPushRepository repository;
  final RemoteNotificationsBridge bridge;
  final String? notificationId;
  PushCapabilities? _capabilities;
  List<NotificationDevice> _devices = [];
  List<NotificationDelivery> _deliveries = [];
  bool busy = false, configured = false;
  bool _closed = false;
  String? error, outcome;
  NotificationPushModel(this.repository,
      {RemoteNotificationsBridge? bridge, this.notificationId})
      : bridge = bridge ?? NativeRemoteNotifications();

  bool get active => !_closed && repository.active;
  PushCapabilities? get capabilities => active ? _capabilities : null;
  List<NotificationDevice> get devices =>
      active ? List.unmodifiable(_devices) : [];
  List<NotificationDelivery> get deliveries =>
      active ? List.unmodifiable(_deliveries) : [];
  bool get canRegister =>
      active &&
      !busy &&
      configured &&
      (_capabilities?.registrationReady ?? false);

  void _clear() {
    _devices = [];
    _deliveries = [];
    _capabilities = null;
    configured = false;
  }

  /// Api 尚无地址 Listenable，页面生命周期与本机定时检查调用此方法；
  /// 只读取本地会话字段，不发送请求。仓储永久失效后不会复活旧页面。
  void verifySession() {
    if (_closed || repository.active) return;
    _clear();
    outcome = null;
    error = '账号或服务地址已变化，请返回后重新打开';
    notifyListeners();
  }

  Future<void> _read() async {
    _clear();
    if (notificationId != null) {
      final values = await repository.deliveries(notificationId!);
      if (active) _deliveries = values;
    } else {
      final capabilities = await repository.capabilities();
      final values = await repository.devices();
      // 无 SDK 返回 null，仅检查可用性，不申请权限、不持有 token。
      final available = await bridge.getRegistration() != null;
      if (active) {
        _capabilities = capabilities;
        _devices = values;
        configured = available;
      }
    }
  }

  Future<void> refresh() async {
    if (!active || busy) {
      verifySession();
      return;
    }
    busy = true;
    error = null;
    _clear();
    notifyListeners();
    try {
      await _read();
    } catch (_) {
      // 不显示平台/HTTP原始错误，避免异常包含 token 或厂商敏感信息。
      _clear();
      if (active) error = '读取通知状态失败，请刷新重试';
    } finally {
      if (!_closed) {
        busy = false;
        verifySession();
        notifyListeners();
      }
    }
  }

  /// confirmed 仅来自本人点击授权确认。系统权限弹窗后重新读取能力、
  /// 原生登记信息和设备版本；等待期间切账号/改地址/撤销均停止旧登记。
  Future<void> register({required bool confirmed}) async {
    if (!confirmed || !canRegister) return;
    final seen = List<NotificationDevice>.of(_devices);
    await _write(() async {
      if (!await bridge.requestPermission()) {
        outcome = '系统通知未授权，未登记设备';
        return;
      }
      if (!active) return;
      final registration = await bridge.getRegistration();
      if (!active) return;
      if (registration == null) {
        outcome = '远程通知通道未配置，未登记设备';
        return;
      }
      final capability = await repository.capabilities();
      if (!capability.registrationReady) {
        outcome = '服务端暂不允许登记，请稍后刷新';
        return;
      }
      final latest = await repository.devices();
      final old = seen
          .where((d) => d.installationId == registration.installationId)
          .firstOrNull;
      final now = latest
          .where((d) => d.installationId == registration.installationId)
          .firstOrNull;
      if (old?.id != now?.id || old?.version != now?.version) {
        outcome = '设备版本已变化，请刷新核对后重新授权';
        return;
      }
      await repository.register(registration, old?.version ?? 0);
      if (active) outcome = '设备已登记（合成通道），未开启真实推送';
    });
  }

  Future<void> revoke(NotificationDevice seen) async {
    if (!active ||
        busy ||
        seen.status != 'active' ||
        !_devices.contains(seen)) {
      return;
    }
    await _write(() async {
      final latest = await repository.devices();
      final now = latest.where((d) => d.id == seen.id).firstOrNull;
      if (now == null ||
          now.version != seen.version ||
          now.status != 'active') {
        outcome = '设备版本已变化，请刷新核对后重新撤销';
        return;
      }
      // 只提交本人所见版本，不把刷新得到的新版本静默替换为写入依据。
      await repository.revoke(seen);
      if (active) outcome = '设备已撤销';
    });
  }

  Future<void> _write(Future<void> Function() action) async {
    busy = true;
    error = null;
    outcome = null;
    notifyListeners();
    try {
      await action();
    } catch (_) {
      if (active) outcome = '提交结果未确认或版本冲突，请刷新核对；不会自动重试';
    } finally {
      _clear();
      if (active) {
        try {
          await _read();
        } catch (_) {
          _clear();
          if (active) error = '重新读取状态失败，请刷新核对';
        }
      }
      if (!_closed) {
        busy = false;
        verifySession();
        notifyListeners();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    repository.invalidate();
    _clear();
    super.dispose();
  }
}
