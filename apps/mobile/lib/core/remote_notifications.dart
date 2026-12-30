import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

bool notificationUuid(Object? value) =>
    value is String &&
    RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
        .hasMatch(value);

/// 令牌只在原生桥与一次登记请求之间短暂存在；不得写入草稿、日志、
/// 页面状态或 toString。安装编号由未来原生 SDK 持有，Flutter 不伪造。
class PushRegistration {
  final String installationId, platform, channel, token;
  const PushRegistration(
      this.installationId, this.platform, this.channel, this.token);

  /// 与服务端 DTO 一致：1–4096 个 ASCII 33..126 字符，不允许空格、
  /// 控制符或 Unicode。限定为单字节输入以遵守服务端密文存储容量边界，
  /// 不能只检查 Dart 字符数；不裁剪/替换令牌，避免改变 SDK 原始凭据。
  /// 仓储在 POST 前复用 parse，测试替身直接构造对象也不能绕过此校验。
  static bool _validToken(Object? token) =>
      token is String &&
      token.isNotEmpty &&
      token.length <= 4096 &&
      token.codeUnits.every((unit) => unit >= 33 && unit <= 126);

  static PushRegistration? parse(Object? value) {
    if (value is! Map ||
        !notificationUuid(value['installation_id']) ||
        !['android', 'ios'].contains(value['platform']) ||
        value['channel'] != 'synthetic' ||
        !_validToken(value['token'])) {
      return null;
    }
    // 当前仅支持合成通道；未来生产 SDK 必须连同后端能力契约单独接入。
    return PushRegistration(
        value['installation_id'] as String,
        value['platform'] as String,
        value['channel'] as String,
        value['token'] as String);
  }
}

/// 只允许原生远程收件/用户打开远程通知事件，不能由本地提醒或状态页面构造。
/// scope 是本次登录绑定的非凭据随机标识，阻止旧账号排队事件串入新会话。
class RemoteNotificationEvent {
  final String notificationId, deliveryId, deviceId, eventId, state;
  const RemoteNotificationEvent(this.notificationId, this.deliveryId,
      this.deviceId, this.eventId, this.state);

  static RemoteNotificationEvent? parse(Object? value, String scope) {
    if (value is! Map ||
        value['scope'] != scope ||
        value['source'] != 'remote' ||
        !['received', 'opened'].contains(value['state']) ||
        !['notification_id', 'delivery_id', 'device_id', 'event_id']
            .every((key) => notificationUuid(value[key]))) {
      return null;
    }
    return RemoteNotificationEvent(
        value['notification_id'] as String,
        value['delivery_id'] as String,
        value['device_id'] as String,
        value['event_id'] as String,
        value['state'] as String);
  }
}

abstract interface class RemoteNotificationsBridge {
  Future<PushRegistration?> getRegistration();
  Future<bool> requestPermission();
  Future<void> bind(
      String scope, Future<void> Function(RemoteNotificationEvent) onEvent);
  Future<void> unbind();
}

/// 可选桥与现有 qxb/native_notifications 本地提醒通道完全分开。
/// 未安装生产 SDK/原生实现时返回 null/false；不制造 token 或成功状态。
/// 原生实现必须只在匹配 scope 的远程 SDK 回调中触发 remoteNotification，
/// 同一原生事件重送必须保持 event_id；这里不把任何前台展示转换为回执。
class NativeRemoteNotifications implements RemoteNotificationsBridge {
  static const channel = MethodChannel('qxb/remote_notifications');
  bool get supported =>
      !kIsWeb &&
      [TargetPlatform.android, TargetPlatform.iOS]
          .contains(defaultTargetPlatform);
  int _generation = 0;

  @override
  Future<PushRegistration?> getRegistration() async {
    if (!supported) return null;
    try {
      return PushRegistration.parse(
          await channel.invokeMethod<Object?>('getRegistration'));
    } on PlatformException {
      return null;
    } on MissingPluginException {
      return null;
    }
  }

  @override
  Future<bool> requestPermission() async {
    if (!supported) return false;
    try {
      return await channel.invokeMethod<bool>('requestPermission') == true;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    }
  }

  @override
  Future<void> bind(String scope,
      Future<void> Function(RemoteNotificationEvent) onEvent) async {
    if (!supported) return;
    final generation = ++_generation;
    channel.setMethodCallHandler((call) async {
      if (generation != _generation || call.method != 'remoteNotification') {
        return;
      }
      final event = RemoteNotificationEvent.parse(call.arguments, scope);
      if (event != null) await onEvent(event);
    });
    try {
      await channel.invokeMethod<void>('setReceiptScope', {'scope': scope});
    } on PlatformException {
      if (generation == _generation) channel.setMethodCallHandler(null);
    } on MissingPluginException {
      if (generation == _generation) channel.setMethodCallHandler(null);
    }
  }

  @override
  Future<void> unbind() async {
    ++_generation;
    channel.setMethodCallHandler(null);
    // 先解除 Dart 回调；旧原生事件即便迟到也不能由后续新 scope 接收。
    // 不调用本地 clear，不更改退出时既有系统提醒清理行为。
  }
}
