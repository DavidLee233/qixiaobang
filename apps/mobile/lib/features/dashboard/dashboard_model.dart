import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import '../actions/action_repository.dart';
import '../matters/matter_repository.dart';
import '../metrics/metric_repository.dart';
import '../tasks/report_plan.dart';

/// 聚合时间和条目更新时间统一按北京时间展示，避免出差时设备时区改变日期。
/// 只返回到分钟的展示文本，业务日期、截止日及逾期天数仍直接使用服务端字段。
String dashboardBeijingTime(DateTime instant) =>
    instant.toUtc().add(const Duration(hours: 8)).toString().substring(0, 16);

/// 分类同时是路径白名单。原资源的授权仍由各自详情接口独立核实。
enum DashboardSection {
  approvals('待我审批'),
  overdue('逾期行动'),
  risks('重大风险'),
  intelligence('最新情报'),
  reviews('待复盘行动');

  const DashboardSection(this.label);
  final String label;
}

class DashboardItem {
  final String id, title, status;
  final int version;
  final DateTime updated;
  final String? dueDate, periodEnd;
  final int? overdueDays;

  DashboardItem(Json row)
      : id = row['id'],
        title = row['title'],
        version = row['version'],
        status = row['status'],
        updated = DateTime.parse(row['updated_at']).toUtc(),
        dueDate = row['due_date'],
        periodEnd = row['period_end'],
        overdueDays = row['overdue_days'] {
    // 原详情含多种资源路径，编号只能当作单个路径段；摘要不参与任何写操作。
    if (!RegExp(r'^[A-Za-z0-9_-]{1,36}$').hasMatch(id) || version < 1) {
      throw ApiFailure('待办定位无效，请刷新驾驶舱');
    }
  }
}

class DashboardBatch {
  final int page, size, total;
  final List<DashboardItem> items;

  DashboardBatch(Json data, int expected)
      : page = data['page'],
        size = data['page_size'],
        total = data['total'],
        items = List<Json>.from(data['items'])
            .map(DashboardItem.new)
            .toList(growable: false) {
    if (page != expected ||
        size != 5 ||
        total < 0 ||
        items.length > size ||
        items.length > total) {
      throw ApiFailure('驾驶舱分页信息不匹配，请刷新');
    }
  }
  bool get more => page * size < total;
}

class DashboardSnapshot {
  final String businessDate, overall;
  final DateTime asOf;
  final Map<String, int> counts;
  final Map<DashboardSection, DashboardBatch> pages;
  DashboardSnapshot(Json data)
      : businessDate = data['business_date'],
        asOf = DateTime.parse(data['as_of']).toUtc(),
        overall = data['health']['overall'],
        counts = {
          for (final risk in risks.keys) risk: data['health'][risk] as int
        },
        pages = {
          for (final section in DashboardSection.values)
            section: DashboardBatch(data[section.name], 1)
        };
}

/// 首页是服务端统一快照：不分别查五份列表，不按本页条数推算健康度。
/// 所有下钻复用同一冻结会话，换号后即使路由延迟构建也不会以新身份重查旧编号。
class DashboardRepository {
  final TaskSessionRepository session;
  final bool admin;
  DashboardRepository(Repository source, {required this.admin})
      : session = TaskSessionRepository(source);
  late final matters = MatterRepository(session);
  late final ActionRepository actions = matters.actions;
  late final metrics = MetricRepository(session, admin: admin);

  bool get active => session.active && (session.api.token?.isNotEmpty ?? false);
  Future<Json> _get(String path, [Json? query]) async {
    if (!admin) throw ApiFailure('仅企业在职管理员可查看老板驾驶舱', status: 403);
    if (!active) throw ApiFailure('登录已变化，请重新打开驾驶舱', status: 401);
    return await session.get(path, query) as Json;
  }

  Future<DashboardSnapshot> read() async =>
      DashboardSnapshot(await _get('/dashboard'));
  Future<DashboardBatch> page(DashboardSection section, int next) async =>
      DashboardBatch(
          await _get(
              '/dashboard/${section.name}', {'page': next, 'page_size': 5}),
          next);
}

/// 分区可并行翻页；同一区域一次只允许一个请求。全局刷新、离开页面、
/// 账号变化和权限失效都会使先前所有请求作废，避免迟到的旧响应恢复私有标题。
class DashboardModel extends ChangeNotifier {
  final DashboardRepository repository;
  DashboardModel(this.repository);
  DashboardSnapshot? _data;
  int _generation = 0;
  bool _disposed = false;
  bool loading = false;
  String? error;
  final paging = <DashboardSection>{};
  final failures = <DashboardSection, ({int page, String message})>{};

  bool get active {
    if (!_disposed && repository.active) return true;
    _clear();
    return false;
  }

  DashboardSnapshot? get data => active ? _data : null;
  bool check() {
    if (active) return _data != null;
    _signal();
    return false;
  }

  void _signal() {
    if (!_disposed) notifyListeners();
  }

  void _clear() {
    _generation++;
    _data = null;
    loading = false;
    error = null;
    failures.clear();
    paging.clear();
  }

  String _message(Object e) => e is ApiFailure ? e.message : '暂时无法读取，请重试';

  Future<void> refresh() async {
    if (!active || loading) {
      _signal();
      return;
    }
    _clear();
    final request = _generation;
    loading = true;
    _signal();
    try {
      final next = await repository.read();
      if (active && request == _generation) _data = next;
    } catch (e) {
      if (active && request == _generation) error = _message(e);
    } finally {
      if (request == _generation) loading = false;
      _signal();
    }
  }

  Future<void> turn(DashboardSection section, int next) async {
    if (!check() || paging.contains(section)) return;
    final current = _data!.pages[section]!;
    if (next < 1 ||
        (current.page - next).abs() != 1 ||
        (next > current.page && !current.more)) {
      return;
    }
    final request = _generation;
    paging.add(section);
    failures.remove(section);
    _signal();
    try {
      final batch = await repository.page(section, next);
      if (active && request == _generation) _data!.pages[section] = batch;
    } catch (e) {
      if (!active || request != _generation) return;
      if (e is ApiFailure && const {401, 403, 404, 410}.contains(e.status)) {
        // 任一分区失权都不能保留其余分区，包括健康汇总。重新读取必须整页验权。
        _clear();
        error = e.message;
      } else {
        failures[section] = (page: next, message: _message(e));
      }
    } finally {
      if (request == _generation) paging.remove(section);
      _signal();
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _clear();
    super.dispose();
  }
}
