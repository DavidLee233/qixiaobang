import 'dart:async';

import 'package:flutter/services.dart';

/// 平台只负责给予本进程上传时间。音频、端点、登录令牌均不跨越这个通道。
abstract interface class LongUploadLease {
  Future<bool> begin(void Function() onExpired);
  Future<void> end();
}

/// 浏览器没有后台运行许可。页面在失焦时撤销本次授权并取消在途请求。
class ForegroundUploadLease implements LongUploadLease {
  @override
  Future<bool> begin(void Function() onExpired) async => true;
  @override
  Future<void> end() async {}
}

class NativeLongUploadLease implements LongUploadLease {
  static const channel = MethodChannel('qxb/long_meeting_upload');
  static int _serial = 0;
  static int? _owner;
  int? _id;

  @override
  Future<bool> begin(void Function() onExpired) async {
    if (_owner != null) return false;
    final id = ++_serial;
    _owner = _id = id;
    channel.setMethodCallHandler((call) async {
      if (call.method == 'expired' &&
          call.arguments is int &&
          call.arguments == id &&
          _owner == id) {
        onExpired();
      }
    });
    try {
      final ok = await channel
          .invokeMethod<bool>('begin', id)
          .timeout(const Duration(seconds: 10));
      if (ok == true && _owner == id) return true;
    } catch (_) {
      // 旧平台、系统拒绝或启动超时都不能当作已获得后台执行许可。
    }
    if (_owner == id) await end();
    return false;
  }

  @override
  Future<void> end() async {
    final id = _id;
    if (id == null || id != _owner) return;
    _owner = _id = null;
    channel.setMethodCallHandler(null);
    try {
      await channel
          .invokeMethod<void>('end', id)
          .timeout(const Duration(seconds: 5));
    } catch (_) {
      // Dart 已停止发送；平台销毁/超时仍需自行释放，不能因清理失败恢复上传。
    }
  }
}
