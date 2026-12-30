import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../matters/matter_card.dart';
import '../lessons/lesson_repository.dart';
import 'action_repository.dart';
import 'review_data.dart';

/// 复盘与记忆是独立资源。行动入口绑定验收及批准版本；记忆入口只允许
/// 查看已确认且对应本条记忆的回执，不能因记忆仍有效就推断复盘可访问。
class ReviewModel extends ChangeNotifier {
  final ActionRepository repository;
  final String id;
  final ActionDetail? _action;
  final String? _memoryId;
  final int? _dashboardVersion;
  ReviewModel.action(this.repository, ActionDetail action)
      : _dashboardVersion = null,
        _action = action,
        id = action.id,
        _memoryId = null;
  ReviewModel.memory(this.repository, this.id, String memoryId)
      : _dashboardVersion = null,
        _action = null,
        _memoryId = memoryId;

  /// 驾驶舱只提供行动定位，不能以待办摘要代替复盘权限或推断复盘版本。
  /// 由原复盘 GET 核验派发人和批准版本，无需额外读取执行凭证或行动历史。
  ReviewModel.dashboard(this.repository, this.id, int version)
      : _dashboardVersion = version,
        _action = null,
        _memoryId = null;

  ReviewContext? _data;
  ReviewWrite? _pending;
  bool _closed = false;
  bool busy = false;
  ReviewOperation? mode;
  String? error;
  Map<String, String> errors = const {};

  bool get active {
    if (!_closed && repository.active) return true;
    _clear();
    return false;
  }

  ReviewContext? get data => active ? _data : null;
  ShareOrigin? get shareOrigin {
    final item = data?.review;
    if (!ready || item == null || item.status != 'confirmed' || item.expired) {
      return null;
    }
    return (
      actionId: id,
      version: item.version,
      until: item.values['valid_until']!
    );
  }

  bool get retryable => active && _pending != null;
  bool get ready => active && !busy && !retryable;
  bool get editable =>
      (_action?.canReview == true || _dashboardVersion != null) &&
      data != null &&
      (data!.review == null || data!.review!.status == 'pending');

  void _clear() {
    _data = null;
    _pending = null;
    mode = null;
    errors = const {};
    error = null;
  }

  void _notify() {
    if (!_closed) notifyListeners();
  }

  // 点击按钮与退出登录可能在同一帧发生。旧回调既不能发出请求，
  // 也要及时通知页面移除旧表单、经验内容和待确认按钮。
  bool _checkSession() {
    if (active) return true;
    _notify();
    return false;
  }

  void _apply(ReviewContext next) {
    if (_dashboardVersion != null && next.actionVersion != _dashboardVersion) {
      throw ApiFailure('行动版本已变化，请返回驾驶舱刷新', status: 409);
    }
    final action = _action;
    if (action != null &&
        (action.version != next.actionVersion ||
            action.origin.id != next.matterId ||
            action.origin.version != next.matterVersion)) {
      throw ApiFailure('批准版本或行动已变化，请返回行动核对', status: 404);
    }
    if (_memoryId != null &&
        (next.review?.status != 'confirmed' ||
            next.review?.memoryId != _memoryId)) {
      throw ApiFailure('这条记忆的原复盘已不可查看', status: 404);
    }
    _clear();
    _data = next;
    if (next.review == null) mode = ReviewOperation.save;
  }

  Future<void> _read({String? conflict}) async {
    _clear();
    _notify();
    try {
      final result = await repository.review(id);
      if (!active) return;
      _apply(result);
      if (conflict != null) error = '$conflict。已刷新，请核对最新内容。';
    } catch (e) {
      if (active) error = e is ApiFailure ? e.message : '读取复盘失败，请重新加载';
    }
  }

  Future<void> load() async {
    if (!_checkSession() || !ready) return;
    if (_action?.canReview == false) {
      error = '仅已完成行动的派发管理员可以复盘';
      _notify();
      return;
    }
    busy = true;
    await _read();
    busy = false;
    _notify();
  }

  /// 切回前台时复核权限。只有仍是同一份草稿才保留未提交输入；
  /// 二次确认离开前台后必须重新核对，未知回执不自动重放。
  Future<void> resume() async {
    if (!_checkSession()) return;
    if (mode != ReviewOperation.save && !retryable) return load();
    if (busy) return;
    busy = true;
    _notify();
    try {
      final result = await repository.review(id);
      if (!active) return;
      if (result.review?.version != _data?.review?.version ||
          result.actionVersion != _data?.actionVersion ||
          result.matterId != _data?.matterId ||
          result.matterVersion != _data?.matterVersion) {
        _apply(result);
        error = '复盘已更新，请核对最新内容。';
      }
    } catch (e) {
      if (active) {
        _clear();
        error = e is ApiFailure ? e.message : '复盘暂不可用，请重新加载';
      }
    } finally {
      busy = false;
      _notify();
    }
  }

  /// 独立的核对页只展示已保存版本。修改草稿后先返回结果页，
  /// 再由本人选择确认或放弃；不得将上一次点击沿用到新版本。
  void select(ReviewOperation? operation) {
    if (!_checkSession() || !ready || !editable || data!.review == null) return;
    if (operation == ReviewOperation.confirm && data!.review!.expired) return;
    mode = operation;
    errors = const {};
    error = null;
    _notify();
  }

  Future<void> save(Map<String, String> input) async {
    if (!_checkSession() ||
        !ready ||
        !editable ||
        mode != ReviewOperation.save) {
      return;
    }
    errors = reviewErrors(input);
    if (errors.isNotEmpty) {
      error = '请核对${reviewFields[errors.keys.first]}：${errors.values.first}';
      _notify();
      return;
    }
    await _send(ReviewOperation.save, {
      'action_version': data!.actionVersion,
      'version': data!.review?.version ?? 0,
      for (final key in reviewFields.keys) key: input[key]!.trim(),
    });
  }

  Future<void> resolve(ReviewOperation operation,
      {required int version}) async {
    if (!_checkSession() ||
        !ready ||
        !editable ||
        mode != operation ||
        operation == ReviewOperation.save ||
        data!.review?.version != version) {
      return;
    }
    if (operation == ReviewOperation.confirm && data!.review!.expired) {
      error = '有效期已过，请返回修改复盘';
      _notify();
      return;
    }
    await _send(operation, {'version': version, 'confirmed': true});
  }

  Future<void> _send(ReviewOperation operation, Json fields) {
    _pending = (
      operation: operation,
      body: Map<String, dynamic>.unmodifiable(
          {...fields, 'request_key': matterKey()})
    );
    return retry();
  }

  /// 写入互斥。网络结果不明只保留本次不可变正文和键，明确点击后重试；
  /// 同键回执可能已流转多次，直接采用服务端当前状态，不自增版本。
  /// 409 只重读一次，若授权或原批准已失效，不再展示旧稿或自动重放。
  Future<void> retry() async {
    final write = _pending;
    if (!_checkSession() || busy || write == null) return;
    busy = true;
    error = null;
    _notify();
    try {
      final next = await repository.review(id, write: write);
      if (!active) return;
      if (next.review == null ||
          next.review!.version <= (write.body['version'] as int)) {
        throw ApiFailure('未收到新版复盘回执');
      }
      _apply(next);
    } catch (e) {
      if (!active) return;
      final status = e is ApiFailure ? e.status : null;
      final message = e is ApiFailure ? e.message : '未收到有效回执';
      if (status == 409) {
        await _read(conflict: message);
      } else {
        if (status != null && status >= 400 && status < 500 && status != 408) {
          _pending = null;
        }
        if (const {401, 403, 404, 410}.contains(status)) _clear();
        error = message;
      }
    } finally {
      busy = false;
      _notify();
    }
  }

  @override
  void dispose() {
    _closed = true;
    _clear();
    super.dispose();
  }
}
