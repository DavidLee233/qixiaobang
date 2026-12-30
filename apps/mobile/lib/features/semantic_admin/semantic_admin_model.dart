import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import 'semantic_admin_repository.dart';

/// 确认框绑定所见用途、版本、身份和服务器；确认期间发生切换不能写到新目标。
class SemanticEditTicket {
  final int generation;
  final String token, endpoint;
  final SemanticConfiguration configuration;
  const SemanticEditTicket(
      this.generation, this.token, this.endpoint, this.configuration);
}

class SemanticAdminModel extends ChangeNotifier {
  final SemanticAdminRepository repository;
  SemanticPurpose purpose = SemanticPurpose.embedding;
  SemanticConfiguration? configuration;
  bool allowed = false, loading = false, busy = false, needsRefresh = true;
  String? error, notice;
  int generation = 0;
  bool _closed = false;
  String? _token, _endpoint;
  SemanticAdminModel(this.repository);
  bool get _identityCurrent =>
      _token != null &&
      _token!.isNotEmpty &&
      _token == repository.api.token &&
      _endpoint == repository.api.dio.options.baseUrl;
  bool get canWrite =>
      !_closed &&
      _identityCurrent &&
      allowed &&
      !loading &&
      !busy &&
      !needsRefresh &&
      configuration != null;
  SemanticEditTicket? get ticket => canWrite
      ? SemanticEditTicket(generation, _token!, _endpoint!, configuration!)
      : null;
  bool matches(SemanticEditTicket t) =>
      !_closed &&
      _identityCurrent &&
      t.generation == generation &&
      t.token == _token &&
      t.endpoint == _endpoint &&
      identical(configuration, t.configuration);
  void _signal() {
    if (!_closed) notifyListeners();
  }

  void _clear() {
    configuration = null;
    allowed = false;
    needsRefresh = true;
    notice = null;
  }

  Future<void> load({SemanticPurpose? selection}) async {
    if (_closed || busy) return;
    final request = ++generation;
    purpose = selection ?? purpose;
    final selected = purpose;
    _token = repository.api.token;
    _endpoint = repository.api.dio.options.baseUrl;
    bool current() => !_closed && request == generation && _identityCurrent;
    _clear();
    loading = true;
    error = null;
    notice = null;
    _signal();
    try {
      if (!_identityCurrent) throw ApiFailure('未登录', status: 401);
      if (!await repository.access()) throw ApiFailure('无权限', status: 403);
      if (!current()) return;
      final result = await repository.read(selected);
      if (!current()) return;
      configuration = result;
      allowed = true;
      needsRefresh = false;
    } catch (e) {
      if (!_closed && request == generation) error = semanticAdminError(e);
    } finally {
      if (!_closed && request == generation) {
        if (!_identityCurrent) {
          _clear();
          error = '身份或服务器已变化，请重新进入页面。';
        }
        loading = false;
        _signal();
      }
    }
  }

  /// 不保存秘密字段。任何结果不确定都关闭写入，必须显式 GET 读回；绝不重放 PUT。
  /// finally 从临时请求中移除密钥；请求完成后的迟到回执不覆盖新身份的页面状态。
  Future<bool> save(
      SemanticEditTicket t, SemanticDraft draft, String key) async {
    if (!canWrite || !matches(t)) {
      if (!_closed && !busy) {
        _clear();
        error = '编辑状态已变化，请刷新后重新编辑。';
        _signal();
      }
      return false;
    }
    final invalid = draft.validate(t.configuration, key: key);
    if (invalid != null) {
      error = invalid;
      _signal();
      return false;
    }
    final body = draft.body(t.configuration);
    if (key.isNotEmpty) body['api_key'] = key;
    busy = true;
    error = null;
    notice = null;
    _signal();
    try {
      final result = await repository.save(t.configuration.purpose, body);
      if (!matches(t)) return false;
      if (result.version != t.configuration.version + 1) {
        throw const FormatException();
      }
      configuration = result;
      generation++;
      needsRefresh = false;
      notice = '配置已保存；未调用厂商';
      return true;
    } catch (e) {
      if (matches(t)) {
        error = semanticAdminError(e);
        needsRefresh = true;
        if (e is ApiFailure && {401, 403}.contains(e.status)) _clear();
      }
      return false;
    } finally {
      body.remove('api_key');
      if (!_closed) {
        busy = false;
        if (!_identityCurrent) {
          _clear();
          error = '身份或服务器已变化，请重新进入页面。';
        }
        _signal();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    generation++;
    _clear();
    super.dispose();
  }
}
