import 'dart:math';
import 'package:flutter/foundation.dart';
import '../../core/api.dart';

/// 核对意图只存内存；网络结果未知时只可按原键、原载荷重试，不再生成新意图。
/// runId 保留原问答调用约定；任务模式存计费记录 id，不能传宿主 task_id。
class UsageResolutionIntent {
  final String runId, key;
  final Json values;
  UsageResolutionIntent(this.runId, Json values)
      : values = Map.unmodifiable(values),
        key = List.generate(16, (_) => Random.secure().nextInt(256))
            .map((n) => n.toRadixString(16).padLeft(2, '0'))
            .join();
}

/// 只读取计量和审计白名单，不接收正文或密钥；后端负责权限及原子结算。
/// 令牌/地址变化立即废弃旧登录的结果，不把另一会话的核对依据留在界面。
class UsageReviewModel extends ChangeNotifier {
  final Api api;

  /// 问答继续使用原契约；会议/报告按阶段计费记录核对，不能用宿主 task_id 结案。
  final bool tasks;
  final String? _token;
  final String _endpoint;
  bool loading = false, busy = false, allowed = false, _closed = false;
  int offset = 0;
  static const pageSize = 20;
  List<Json> pending = [], history = [];
  Json? receipt;
  String? error;
  UsageResolutionIntent? intent;
  UsageReviewModel(this.api, {this.tasks = false})
      : _token = api.token,
        _endpoint = api.dio.options.baseUrl;

  String get prefix => tasks ? '/admin/task-usage' : '/admin/chat-usage';
  String identifier(Json charge) => charge[tasks ? 'id' : 'run_id'] as String;

  bool get active =>
      !_closed && api.token == _token && api.dio.options.baseUrl == _endpoint;
  void signal() {
    if (active) notifyListeners();
  }

  static List<Json> items(dynamic data) => data is Map && data['items'] is List
      ? (data['items'] as List)
          .whereType<Map>()
          .map((v) => Json.from(v))
          .toList()
      : throw const FormatException();

  Future<void> load() async {
    if (!active || loading || busy) return;
    loading = true;
    allowed = false;
    error = null;
    signal();
    try {
      final access = await api.call('GET', '/admin/model-access');
      if (!active) return;
      allowed = access is Map && access['is_platform_admin'] == true;
      if (!allowed) {
        pending = [];
        history = [];
        receipt = null;
        intent = null;
        return;
      }
      final reviews = await api
          .call('GET', prefix, query: {'offset': offset, 'limit': pageSize});
      // 任一等待期间可能登出或切换服务；不能用新会话接着查询旧运营流程。
      if (!active) return;
      final resolutions = await api.call('GET', '$prefix/resolutions',
          query: {'offset': offset, 'limit': pageSize});
      if (!active) return;
      pending = items(reviews);
      history = items(resolutions);
    } catch (e) {
      if (active) {
        pending = [];
        history = [];
        error = e is ApiFailure ? e.toString() : '读取核对记录失败，请刷新';
      }
    } finally {
      loading = false;
      signal();
    }
  }

  Future<Json?> details(String runId) async {
    if (!active || !allowed || busy || intent != null) return null;
    try {
      final data =
          await api.call('GET', '$prefix/${Uri.encodeComponent(runId)}');
      if (!active || data is! Map) return null;
      return Json.from(data);
    } catch (e) {
      if (active) error = e is ApiFailure ? e.toString() : '无法读取当前版本，请刷新';
      signal();
      return null;
    }
  }

  Future<bool> submit(UsageResolutionIntent request) async {
    if (!active ||
        !allowed ||
        busy ||
        (intent != null && !identical(intent, request))) {
      return false;
    }
    intent = request;
    busy = true;
    error = null;
    signal();
    var success = false;
    try {
      final data = await api.call(
          'POST', '$prefix/${Uri.encodeComponent(request.runId)}/resolve',
          body: request.values, idempotencyKey: request.key);
      if (!active || data is! Map) return false;
      receipt = Json.from(data);
      intent = null;
      success = true;
    } catch (e) {
      if (active) {
        error = e is ApiFailure ? e.toString() : '结案结果暂未确认，请刷新回执或重试原请求';
        // 明确拒绝未执行的请求可重新核对；网络/5xx 保留原键，禁止自动重投。
        if (e is ApiFailure && [401, 403, 404, 409, 422].contains(e.status)) {
          intent = null;
        }
        if (e is ApiFailure && [401, 403].contains(e.status)) {
          allowed = false;
          pending = [];
          history = [];
          receipt = null;
        }
      }
    } finally {
      busy = false;
      signal();
    }
    if (success) await load();
    return success;
  }

  @override
  void dispose() {
    _closed = true;
    intent = null;
    pending = [];
    history = [];
    receipt = null;
    super.dispose();
  }
}
