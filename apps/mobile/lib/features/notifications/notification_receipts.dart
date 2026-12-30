import 'dart:async';
import 'dart:math';

import '../../core/api.dart';
import '../../core/private_identity_scope.dart';
import '../../core/remote_notifications.dart';
import '../../core/resource.dart';
import 'notification_push_repository.dart';

/// 跟随根会话存在，独立于通知页面。只有已登录且具有服务端稳定身份时
/// 才监听；登录/退出立即解除旧监听，地址变化由本机检查关闭旧绑定。
/// scope 每次绑定随机生成且不含账号/凭据，原生事件必须原样带回，
/// 不接受上一会话积压事件；退出仍由 Session.clear 执行原本地 clear。
class NotificationReceipts {
  final Session session;
  final RemoteNotificationsBridge bridge;
  NotificationPushRepository? _repository;
  Timer? _watch;
  bool _closed = false;
  int _generation = 0;
  final Set<String> _pending = {};
  NotificationReceipts(this.session, {RemoteNotificationsBridge? bridge})
      : bridge = bridge ?? NativeRemoteNotifications() {
    session.addListener(_sync);
    _sync();
  }

  void _detach() {
    _watch?.cancel();
    _watch = null;
    ++_generation;
    _repository?.invalidate();
    _repository = null;
    _pending.clear();
    unawaited(bridge.unbind());
  }

  void _sync() {
    if (_closed) return;
    if (session.identity == null ||
        session.api.token == null ||
        privateIdentityScope(session.api) == null) {
      _detach();
      return;
    }
    if (_repository?.active ?? false) return;
    _detach();
    final repository = NotificationPushRepository(Repository(session.api));
    _repository = repository;
    _watch = Timer.periodic(const Duration(milliseconds: 500), (_) {
      if (!repository.active) _detach();
    });
    final generation = _generation;
    final random = Random.secure();
    final scope = List.generate(
            24, (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0'))
        .join();
    unawaited(bridge.bind(scope, (event) async {
      if (_closed ||
          generation != _generation ||
          !repository.active ||
          !_pending.add(event.eventId)) {
        return;
      }
      try {
        final capabilities = await repository.capabilities();
        if (!capabilities.receiptModes.contains(event.state)) return;
        // 只查事件所指通知，匹配投递/设备。绝不遍历其它投递生成回执。
        final deliveries = await repository.deliveries(event.notificationId);
        if (!deliveries.any(
            (d) => d.id == event.deliveryId && d.deviceId == event.deviceId)) {
          return;
        }
        if (_closed || generation != _generation || !repository.active) return;
        await repository.receipt(event);
      } catch (_) {
        // 原生/网络/授权失败不记录事件原文、不伪报成功、不自动重投。
        // 若原生 SDK 明确重送，必须保持同一 event_id，由后端负责幂等。
      } finally {
        if (generation == _generation) _pending.remove(event.eventId);
      }
    }));
  }

  void dispose() {
    _closed = true;
    session.removeListener(_sync);
    _watch?.cancel();
    _detach();
  }
}
