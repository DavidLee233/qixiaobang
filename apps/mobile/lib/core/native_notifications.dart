import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

/// 原生通知桥只传服务端通知编号；不传业务正文、登录凭据或外部跳转。
/// 只在用户主动操作时请求系统授权；不将本地展示当作远程推送送达。
class NativeNotifications {
  static const channel = MethodChannel('qxb/native_notifications');
  bool get supported =>
      !kIsWeb && defaultTargetPlatform == TargetPlatform.android;

  /// beforeShow 由业务调用方重新读取并确认服务端授权，不传入正文或凭据。
  /// 权限弹窗结束后才执行复核，避免等待期间来源失效仍使用先前的缓存。
  /// 返回 false 时不展示、不自动重发；调用方仍须只从用户主动操作进入。
  Future<bool> show(String id, {Future<bool> Function()? beforeShow}) async {
    if (!supported ||
        !RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
            .hasMatch(id)) {
      return false;
    }
    try {
      final allowed = await channel.invokeMethod<bool>('permission') ?? false;
      if (!allowed &&
          (await channel.invokeMethod<bool>('requestPermission') != true)) {
        return false;
      }
      if (beforeShow != null && !await beforeShow()) return false;
      return await channel.invokeMethod<bool>('show', {'id': id}) == true;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    }
  }

  Future<void> clear() async {
    if (!supported) return;
    try {
      await channel.invokeMethod<void>('clear');
    } on PlatformException {
      // 系统通知不可用不影响本地退出；没有自动重发。
    } on MissingPluginException {
      // 其它端及未装桥的测试环境保持可退出。
    }
  }
}
