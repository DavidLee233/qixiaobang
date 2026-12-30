import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../matters/matter_card.dart';

/// 同一页只绑定一份服务端授权结果。加载和提交互斥，管理读写的生命周期；
/// 不缓存跨账号数据，不自动补发。具体页面负责定义可执行操作和正文白名单。
abstract class RecordModel<T extends Object> extends ChangeNotifier {
  bool get sessionActive;
  Future<T> read();
  Future<T> post(Json body) => throw UnsupportedError('只读页面');
  bool sameRevision(T old, T next) => false;
  void resetEditor() {}

  T? _data;
  Json? _pending;
  bool _disposed = false;
  bool busy = false;
  String? error, notice;
  T? get data => active ? _data : null;
  bool get active {
    if (!_disposed && sessionActive) return true;
    _clear();
    return false;
  }

  bool get retryable => active && _pending != null;
  bool get ready => active && !busy && !retryable;
  bool get finished => false;

  void _clear() {
    _data = null;
    _pending = null;
    error = notice = null;
    resetEditor();
  }

  void signal() {
    if (!_disposed) notifyListeners();
  }

  bool check() {
    if (!active) signal();
    return ready;
  }

  void warn(String message) {
    error = message;
    notice = null;
    signal();
  }

  /// 返回前台时重新授权。同版本、同权限才可保留正在编辑的输入。
  /// 重新加载失败时移除不可再验证的正文。409 仅读取一次，不套用新版本重写。
  Future<void> load({bool resume = false}) async {
    if (!active) {
      signal();
      return;
    }
    if (busy || finished || (retryable && !resume)) return;
    busy = true;
    await _refresh(keep: resume);
    busy = false;
    signal();
  }

  Future<void> _refresh({bool keep = false, String? conflict}) async {
    final old = _data;
    if (!keep) _clear();
    signal();
    try {
      final next = await read();
      if (!active) return;
      if (keep && old != null && sameRevision(old, next)) return;
      _clear();
      _data = next;
      if (conflict != null) error = '$conflict。已刷新，请重新核对。';
    } catch (e) {
      if (active) {
        _clear();
        error = e is ApiFailure ? e.message : '读取失败，请重新加载';
      }
    }
  }

  /// 只有用户明确确认才能形成一次写入意图。未知结果冻结路径所需的上下文、
  /// 正文和键，重试仍由本人操作。部门分配没有请求键，只允许回读后重新核对。
  @protected
  Future<void> send(Json fields,
      {required bool confirmed, bool keyed = true}) async {
    if (!check() || _data == null || !confirmed) return;
    _pending = Map.unmodifiable(<String, dynamic>{
      ...fields,
      'confirmed': true,
      if (keyed) 'request_key': matterKey()
    });
    await retry();
  }

  Future<void> retry() async {
    if (!active) {
      signal();
      return;
    }
    final intent = _pending;
    if (busy || intent == null) return;
    busy = true;
    error = notice = null;
    signal();
    try {
      final next = await post(intent);
      if (!active) return;
      _clear();
      _data = next;
      notice = '操作成功，已显示最新结果。';
    } catch (e) {
      if (!active) return;
      final status = e is ApiFailure ? e.status : null;
      final message = e is ApiFailure ? e.message : '未收到有效回执';
      if (status == 409) {
        await _refresh(conflict: message);
      } else if (const {401, 403, 404, 410}.contains(status)) {
        _clear();
        error = message;
      } else if (status != null &&
          status >= 400 &&
          status < 500 &&
          status != 408) {
        _pending = null;
        error = message;
      } else if (!intent.containsKey('request_key')) {
        await _refresh(conflict: '$message，操作结果待核对');
      } else {
        error = message;
      }
    } finally {
      busy = false;
      signal();
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _clear();
    super.dispose();
  }
}
