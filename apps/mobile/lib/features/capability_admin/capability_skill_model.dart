import 'package:flutter/foundation.dart';

import '../../core/resource.dart';
import 'capability_admin_repository.dart';

/// 问答仅消费成员受权目录，不读取后台草稿。使用企业固定版组成服务端规定的 ID。
/// 刷新不自动选中技能；读取失败仅禁用未确认的动态项，三个内置项始终可选。
class CapabilitySkillModel extends ChangeNotifier {
  final CapabilityAdminRepository repository;
  CapabilitySkillModel(Repository repository)
      : repository = CapabilityAdminRepository(repository);

  static const builtins = {
    'general': '通用决策',
    'pricing': '定价评估',
    'cashflow': '现金流复盘'
  };
  final List<CapabilityItem> _items = [];
  List<CapabilityItem> get items =>
      active ? List.unmodifiable(_items) : const [];
  bool loading = false, loaded = false, hasMore = false;
  String? error;
  int _generation = 0, _page = 0;
  bool _closed = false;
  late final String? _token = repository.repository.api.token;
  late final String _endpoint = repository.repository.api.dio.options.baseUrl;
  bool get active =>
      !_closed &&
      _token == repository.repository.api.token &&
      _endpoint == repository.repository.api.dio.options.baseUrl;

  String id(CapabilityItem item) =>
      'capability:${item.id}:${item.selectedRevision}';
  bool allows(String selected) =>
      builtins.containsKey(selected) ||
      (active && loaded && _items.any((item) => id(item) == selected));

  void _signal() {
    if (!_closed) notifyListeners();
  }

  Future<void> load({bool more = false}) async {
    if (!active || (more && (!hasMore || loading))) return;
    final generation = ++_generation;
    final page = more ? _page + 1 : 1;
    if (!more) {
      _items.clear();
      loaded = false;
      hasMore = false;
    }
    loading = true;
    error = null;
    _signal();
    try {
      final result = await repository.catalog(
          CapabilityKind.skill, CapabilityScope.member, page);
      if (!active || generation != _generation) return;
      for (final item in result.items) {
        // 后端仍在创建/领取/外发/终结处重新鉴权；本地筛选只防止误选不可用项。
        if (item.enabled == true &&
            item.available == true &&
            item.status == 'published' &&
            item.selectedRevision != null &&
            RegExp(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
                .hasMatch(item.id)) {
          _items.removeWhere((old) => old.id == item.id);
          _items.add(item);
        }
      }
      _page = result.page;
      hasMore = result.hasNext;
      loaded = true;
    } catch (_) {
      if (active && generation == _generation) {
        if (!more) {
          _items.clear();
          loaded = false;
        }
        error = '企业技能目录暂不可用，可继续使用内置分析方式。请刷新后重新选择企业技能。';
      }
    } finally {
      if (active && generation == _generation) {
        loading = false;
        _signal();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    _items.clear();
    super.dispose();
  }
}
