import 'package:flutter/foundation.dart';

import 'api.dart';

/// Repository 封装数据通道，ViewModel 管理并发和可见状态；
/// 查询可手动重试，写入不乐观更新，必须收到持久化回执后再刷新。
class Repository {
  final Api api;
  Object? _scope;
  String? _base;
  bool _expired = false;
  Repository(this.api) {
    if (api.token != null) _bind();
  }

  // 启动时可能先构造仓储，之后才恢复地址和登录。首次请求才绑定空仓储；
  // 已登录时构造的仓储则必须立即绑定，不能等旧页面回调时才选择账号。
  void _bind() {
    _scope = api.resourceScope;
    _base = api.dio.options.baseUrl;
  }

  // 旧页面不能借用新账号的令牌。请求前拒绝出站，返回后拒收迟到的私有数据；
  // 即便地址切回，也必须重新进入业务页。权限始终由服务端逐次校验。
  bool get sessionValid {
    if (_scope == null) return true;
    if (_scope != api.resourceScope || _base != api.dio.options.baseUrl) {
      _expired = true;
    }
    return !_expired;
  }

  void _requireSession() {
    if (_scope == null) _bind();
    if (!sessionValid) throw ApiFailure('账号或服务地址已变化，请返回后重新打开');
  }

  Future<dynamic> get(String path, [Json? query]) async {
    _requireSession();
    final token = api.token;
    final result = await api.call('GET', path, query: query);
    _requireSession();
    if (token != api.token) throw ApiFailure('登录凭据已刷新，请重新读取');
    return normalize(result);
  }
  static dynamic normalize(dynamic value) {
    if (value is List) return value.map(normalize).toList();
    if (value is Map) {
      final result = Map<String, dynamic>.from(value);
      if (result['data'] is Map && result.containsKey('version')) {
        // 冲突检测只用服务端信封中的版本与编号，不能被业务字段覆盖。
        final fields = Map<String, dynamic>.from(result.remove('data') as Map);
        fields.remove('version');
        if (result.containsKey('id')) fields.remove('id');
        result.addAll(fields);
      }
      if (result['items'] is List) result['items'] = normalize(result['items']);
      return result;
    }
    return value;
  }

  Future<dynamic> write(String method, String path, Json body, {String? key}) async {
    _requireSession();
    final token = api.token;
    final result = await api.call(method, path, body: body, idempotencyKey: key);
    _requireSession();
    if (token != api.token) throw ApiFailure('登录凭据已刷新，请核对提交结果');
    return result;
  }
}

class ResourceModel extends ChangeNotifier {
  final Repository repository;
  final String path;
  dynamic _data;
  dynamic get data {
    if (!repository.sessionValid) _data = null;
    return _data;
  }
  set data(dynamic value) => _data = value;
  Object? error;
  bool loading = false;
  bool saving = false;
  bool _closed = false;
  int _generation = 0;
  DateTime? _lastRead;
  // 非界面调用使用系统时间；工作区由宿主注入与桌面最近对话相同的时钟。
  DateTime Function() readClock = DateTime.now;
  bool get recentlyRead {
    final previous = _lastRead;
    if (previous == null) return false;
    final elapsed = readClock().difference(previous);
    return !elapsed.isNegative && elapsed < const Duration(seconds: 5);
  }

  /// 推入导航栈的通知、来源详情不在工作区标签内，恢复前台仍需立即复核。
  bool get recheckOnResume => false;

  static const workspaceLists = {
    '/conversations',
    '/knowledge-documents',
    '/memory-candidates',
    '/shares',
    '/intelligence/topics',
    '/intelligence/tasks',
    '/intelligence/automation/runs',
    '/notifications',
    '/settings/feedback',
    '/meetings',
    '/reports'
  };
  static const offsetLists = {
    '/files',
    '/commerce/products',
    '/commerce/orders',
    '/commerce/ledger',
    '/commerce/batches',
    '/commerce/subscriptions',
    '/commerce/entitlement-plans'
  };
  final int pageSize;
  late final bool paginated, offsetPaging;
  Json query = {};
  ResourceModel(this.repository, this.path, {this.pageSize = 20}) {
    offsetPaging = offsetLists.contains(path);
    paginated = offsetPaging ||
        workspaceLists.contains(path) ||
        path.endsWith('/messages');
    query = pageQuery;
  }
  Json get pageQuery => !paginated
      ? {}
      : offsetPaging
          ? {'offset': 0, 'limit': pageSize}
          : {'page': 1, 'page_size': pageSize};
  int get currentPage => offsetPaging
      ? ((query['offset'] as int? ?? 0) ~/ pageSize) + 1
      : query['page'] as int? ?? 1;
  bool get hasPrevious => currentPage > 1;
  bool get hasNext =>
      !loading &&
      error == null &&
      (data is Map && data['total'] is int
          ? currentPage * pageSize < (data['total'] as int)
          : rows(data).length == pageSize);
  Future<void> movePage(int delta) async {
    if (loading || (delta < 0 && !hasPrevious) || (delta > 0 && !hasNext)) {
      return;
    }
    await load(filter: {
      ...query,
      if (offsetPaging)
        'offset': (currentPage - 1 + delta) * pageSize
      else
        'page': currentPage + delta
    });
  }

  void signal() {
    if (!_closed) notifyListeners();
  }

  Future<void> load({Json? filter}) async {
    final generation = ++_generation;
    if (filter != null) query = {...pageQuery, ...filter};
    loading = true;
    error = null;
    signal();
    try {
      final result = await repository.get(path, query);
      if (generation == _generation && !_closed) {
        data = result;
        _lastRead = readClock();
      }
    } catch (e) {
      if (generation == _generation) {
        error = e;
        _lastRead = null;
        // 短暂断网可保留已有列表，身份、授权或资源失效后则须立即移除旧内容。
        if (e is ApiFailure && const {401, 403, 404, 410}.contains(e.status)) {
          data = null;
        }
      }
    } finally {
      if (generation == _generation) {
        loading = false;
        signal();
      }
    }
  }

  Future<dynamic> mutate(
    String method,
    String target,
    Json body, {
    String? key,
  }) async {
    if (saving) throw ApiFailure('操作正在提交，请稍候');
    saving = true;
    signal();
    try {
      return await repository.write(method, target, body, key: key);
    } on ApiFailure catch (failure) {
      if (!repository.sessionValid ||
          const {401, 403, 404, 410}.contains(failure.status)) {
        // 拒绝写入时，之前启动的 GET 即便稍后成功也不能重新展示旧授权内容。
        ++_generation;
        loading = false;
        data = null;
        _lastRead = null;
        error = failure;
      }
      rethrow;
    } finally {
      saving = false;
      signal();
    }
  }

  @override
  void dispose() {
    _closed = true;
    _data = null;
    _generation++;
    super.dispose();
  }
}

List<Json> rows(dynamic data) {
  final value = data is List
      ? data
      : data is Map
          ? data['items']
          : null;
  return value is List
      ? value.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList()
      : [];
}
