import 'dart:async';
import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import '../../core/api.dart';
import '../../core/private_identity_scope.dart';

/// 只保存请求定位信息，不保存音频、来源、转写文字、授权选择或凭据。
/// 协议版本不认识、内容损坏时失败关闭，不能当作“没有待恢复任务”。
class VoiceRecoveryIntent {
  final String requestKey;
  final String? taskId;
  const VoiceRecoveryIntent(this.requestKey, [this.taskId]);

  static bool validKey(String key) =>
      RegExp(r'^[A-Za-z0-9_-]{1,100}$').hasMatch(key);
  static bool validId(String id) =>
      RegExp(r'^[A-Za-z0-9-]{1,36}$').hasMatch(id);

  String encode() {
    if (!validKey(requestKey) || (taskId != null && !validId(taskId!))) {
      throw const FormatException();
    }
    return jsonEncode({
      'schema_version': 1,
      'request_key': requestKey,
      'task_id': taskId,
    });
  }

  static VoiceRecoveryIntent decode(String raw) {
    if (raw.length > 1024) throw const FormatException();
    final value = jsonDecode(raw);
    if (value is! Map ||
        value.length != 3 ||
        !value.keys
            .toSet()
            .containsAll({'schema_version', 'request_key', 'task_id'}) ||
        value['schema_version'] is! int ||
        value['schema_version'] != 1 ||
        value['request_key'] is! String ||
        !validKey(value['request_key'] as String) ||
        (value['task_id'] != null &&
            (value['task_id'] is! String ||
                !validId(value['task_id'] as String)))) {
      throw const FormatException();
    }
    return VoiceRecoveryIntent(
        value['request_key'] as String, value['task_id'] as String?);
  }
}

abstract interface class VoiceRecoveryStorage {
  Future<String?> read(String slot);
  Future<void> write(String slot, String value);
  Future<void> delete(String slot);
}

/// 独立于 qxb. 会话命名空间，退出登录清会话但保留原身份的恢复定位。
/// 下次须重新经服务端登录，且由本人手动查询；安全存储不可用时不发送转写。
class SecureVoiceRecoveryStorage implements VoiceRecoveryStorage {
  final FlutterSecureStorage storage;
  const SecureVoiceRecoveryStorage(
      [this.storage = const FlutterSecureStorage()]);
  @override
  Future<String?> read(String slot) => storage.read(key: slot);
  @override
  Future<void> write(String slot, String value) =>
      storage.write(key: slot, value: value);
  @override
  Future<void> delete(String slot) => storage.delete(key: slot);
}

/// 每身份/端点仅保留一个未明确关闭的意图，先持久化再允许 POST。
/// 同一 Flutter isolate 的读改写串行，清理使用所见原值比较，旧页面不能
/// 删除新意图。不是跨设备锁；服务端幂等和权限仍是最终边界。
class VoiceRecoveryRepository {
  final VoiceRecoveryStorage storage;
  final bool Function() active;
  final String? _scope;
  final String purpose;
  static final _locks = <String, Future<void>>{};
  String? _observed;
  bool _hasObserved = false;

  VoiceRecoveryRepository(Api api,
      {required this.active,
      this.storage = const SecureVoiceRecoveryStorage(),
      this.purpose = 'decision'})
      : _scope = privateIdentityScope(api) {
    if (!RegExp(r'^[a-z][a-z0-9_.]{0,63}$').hasMatch(purpose)) {
      throw const FormatException();
    }
  }

  String get _slot {
    final scope = _scope;
    if (scope == null || scope.length > 2048) throw const FormatException();
    // Base64 是编码而非加密；完整键和值都只交由系统安全存储持有，不输出日志。
    // 保持原问答键兼容；字段用途不保存正文，且不能误取问答或其它字段的任务。
    final namespace = purpose == 'decision' ? '' : '$purpose.';
    return 'qxb_voice_recovery.v1.$namespace${base64Url.encode(utf8.encode(scope))}';
  }

  void _check() {
    if (!active()) throw const FormatException();
  }

  Future<T> _locked<T>(Future<T> Function(String) action) async {
    _check();
    final slot = _slot;
    final previous = _locks[slot] ?? Future<void>.value();
    final done = Completer<void>();
    _locks[slot] = done.future;
    await previous;
    try {
      _check();
      return await action(slot);
    } finally {
      done.complete();
      if (identical(_locks[slot], done.future)) _locks.remove(slot);
    }
  }

  Future<String?> _read(String slot) async {
    final raw = await storage.read(slot);
    _check();
    return raw;
  }

  Future<void> _write(String slot, VoiceRecoveryIntent intent) async {
    final raw = intent.encode();
    _check();
    await storage.write(slot, raw);
    _check();
    if (await _read(slot) != raw) throw const FormatException();
    _observed = raw;
    _hasObserved = true;
  }

  Future<VoiceRecoveryIntent?> read() => _locked((slot) async {
        final raw = await _read(slot);
        _observed = raw;
        _hasObserved = true;
        return raw == null ? null : VoiceRecoveryIntent.decode(raw);
      });

  Future<VoiceRecoveryIntent> claim(String key) => _locked((slot) async {
        if (await _read(slot) != null) throw const FormatException();
        final intent = VoiceRecoveryIntent(key);
        await _write(slot, intent);
        return intent;
      });

  Future<void> check(String key) => _locked((slot) async {
        final raw = await _read(slot);
        if (raw == null || VoiceRecoveryIntent.decode(raw).requestKey != key) {
          throw const FormatException();
        }
      });

  Future<void> attach(String key, String taskId) => _locked((slot) async {
        final raw = await _read(slot);
        if (raw == null) throw const FormatException();
        final old = VoiceRecoveryIntent.decode(raw);
        if (old.requestKey != key ||
            (old.taskId != null && old.taskId != taskId)) {
          throw const FormatException();
        }
        await _write(slot, VoiceRecoveryIntent(key, taskId));
      });

  /// 只能清除本仓储确实看过的原值。损坏记录也须本人确认后才能清理，
  /// 读取失败没有所见版本时不能盲删。这里只清本机定位，不取消服务端任务。
  Future<void> forget() => _locked((slot) async {
        if (!_hasObserved) throw const FormatException();
        final expected = _observed;
        final raw = await storage.read(slot);
        _check();
        // 上次删除可能已经提交但回执丢失；确认仍为空即可完成，不盲删新值。
        if (raw == null) {
          _observed = null;
          return;
        }
        if (raw != expected) throw const FormatException();
        await storage.delete(slot);
        _check();
        if (await _read(slot) != null) throw const FormatException();
        _observed = null;
      });
}
