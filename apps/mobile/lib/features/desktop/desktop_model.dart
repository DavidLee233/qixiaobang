import 'dart:async';

import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import '../tasks/report_plan.dart';

enum DeskKind {
  conversation('对话', '/conversations'),
  meeting('会议', '/meetings'),
  report('报告', '/reports'),
  memory('记忆', '/memories'),
  document('知识库', '/knowledge-documents');

  final String label, path;
  const DeskKind(this.label, this.path);
  bool get isTask => this == meeting || this == report;
}

String deskText(Object? value) => value is String ? value.trim() : '';

/// 列表只保留可导航的摘要。任务列表可能已有完整成果，记忆也带正文。
/// 打开时需重新验证访问权限，不缓存回答、引用、转写或文件内容。
class DeskEntry {
  final DeskKind kind;
  final String id, title, date;
  final int? version;
  const DeskEntry._(this.kind, this.id, this.title, this.date, this.version);

  static final _id = RegExp(r'^[A-Za-z0-9_-]{1,100}$');

  static DeskEntry? read(DeskKind kind, Json row) {
    final id = row['id'];
    final title = deskText(row[kind == DeskKind.memory ? 'key' : 'title']);
    if (id is! String ||
        !_id.hasMatch(id) ||
        title.isEmpty ||
        row['available'] == false ||
        row['status'] == 'deleted') {
      return null;
    }
    if (kind.isTask) {
      if (row['kind'] != null && row['kind'] != kind.name) return null;
    } else if (row['status'] != null && row['status'] != 'active') {
      return null;
    }
    final time =
        DateTime.tryParse(deskText(row['updated_at'] ?? row['created_at']))
            ?.toLocal();
    final version = row['version'];
    return DeskEntry._(
        kind,
        id,
        title,
        time == null ? '' : time.toIso8601String().substring(0, 10),
        version is int ? version : null);
  }
}

const deskExpired = '登录账号或服务地址已变化，请重新进入工作区。';

String deskFailure(Object error) => switch (error) {
      ApiFailure(status: 401) => '登录已失效，请重新登录。',
      ApiFailure(status: 403 || 404) => '内容不可用或没有查看权限。',
      ApiFailure(status: 409) => '版本已变化，请返回列表刷新。',
      _ => '加载失败，请检查网络后重试。',
    };

/// 生命周期与登录工作区一致。复用任务仓储在 GET 前后冻结令牌、稳定身份
/// 和端点。进入原对话页必须传回原仓储，否则会切断 ChatRunModel
/// 以仓储实例隔离的待确认发送意图。
class DesktopSession extends ChangeNotifier {
  final Repository repository;
  final DateTime Function() readClock;
  final TaskSessionRepository _reads;
  late final history = DesktopCatalog(this, DeskKind.conversation);
  bool _closed = false;
  int fontSize = 15;

  DesktopSession(this.repository, {this.readClock = DateTime.now})
      : _reads = TaskSessionRepository(repository);

  bool get active =>
      !_closed &&
      _reads.active &&
      (_reads.api.token?.trim().isNotEmpty ?? false);

  void resizeText(int step) {
    if (!active) return;
    fontSize = (fontSize + step).clamp(14, 21);
    notifyListeners();
  }

  /// 路由可能仍在退出动画中。先同步禁止读取，下一微任务再通知浮层
  /// 清空视图，避免在 Shell 卸载或替换仓储的 build 期间触发 setState。
  void close() {
    if (_closed) return;
    _closed = true;
    history.dispose();
    scheduleMicrotask(() {
      notifyListeners();
      dispose();
    });
  }

  /// 按所选 ID 重新由服务端验权。任务只走公开可见投影，不读检查点。
  /// 若版本或类型发生变化，要求用户重新选取，不能替换正在阅读的版本。
  Future<Json> detail(DeskEntry entry) async {
    if (!active || entry.kind == DeskKind.conversation) {
      throw StateError('inactive');
    }
    final path = entry.kind.isTask ? '/tasks' : entry.kind.path;
    final data = await _reads.get('$path/${entry.id}');
    if (!active ||
        data is! Json ||
        DeskEntry.read(entry.kind, data)?.id != entry.id) {
      throw ApiFailure('内容不可用', status: 404);
    }
    if (entry.version != null && data['version'] != entry.version) {
      throw ApiFailure('版本已更新', status: 409);
    }
    if (entry.kind.isTask &&
        (data['status'] != 'succeeded' ||
            data['blocked_reason'] != null ||
            (entry.kind == DeskKind.report && !reportResultAvailable(data)))) {
      return {...data}..remove('result');
    }
    return data;
  }
}

/// 一次只查一页。首页和搜索共用对话摘要，其余类别只在用户搜索时创建。
/// 关闭搜索框即销毁。搜索和侧栏都不随构建、缩放发起补偿请求。
class DesktopCatalog extends ChangeNotifier {
  final DesktopSession session;
  final DeskKind kind;
  DesktopCatalog(this.session, this.kind);

  static const _size = 20;
  final _entries = <String, DeskEntry>{};
  int _page = 0;
  DateTime? _firstPageRead;
  bool _closed = false;
  bool busy = false, more = false;
  String? error;

  Iterable<DeskEntry> get entries =>
      session.active ? _entries.values : const [];
  bool get started => _page != 0 || busy || error != null;

  /// 与工作区列表一致，从首页读取完成起计五秒，手动刷新也重新计时。
  /// 仅在决策页重新可见时检查，不轮询，翻页不改变首页新鲜度。
  /// 失败后保留重试入口，尤其不能在切页时反复请求已被拒绝的历史。
  void refreshIfStale() {
    if (kind != DeskKind.conversation || error != null) return;
    final previous = _firstPageRead;
    if (previous != null) {
      final elapsed = session.readClock().difference(previous);
      if (!elapsed.isNegative && elapsed < const Duration(seconds: 5)) return;
    }
    load();
  }

  Future<void> load({bool next = false}) async {
    if (_closed || !session.active || busy || (next && !more)) return;
    final page = next ? _page + 1 : 1;
    busy = true;
    error = null;
    if (!next) {
      _entries.clear();
      _page = 0;
      more = false;
    }
    notifyListeners();
    try {
      final result = await session._reads.get(kind.path, {
        'page': page,
        'page_size': _size,
        if (kind == DeskKind.memory) 'status': 'active',
      });
      if (_closed || !session.active) return;
      if (result is! List &&
          (result is! Map ||
              result['items'] is! List ||
              (result['page'] != null && result['page'] != page))) {
        throw const FormatException();
      }
      final batch = rows(result);
      for (final row in batch) {
        final entry = DeskEntry.read(kind, row);
        if (entry != null) _entries[entry.id] = entry;
      }
      final total = result is Map ? result['total'] : null;
      more = batch.isNotEmpty &&
          (total is int ? page * _size < total : batch.length == _size);
      _page = page;
      if (!next && kind == DeskKind.conversation) {
        _firstPageRead = session.readClock();
      }
    } catch (failure) {
      if (_closed) return;
      // 包括翻页被拒的情况，不展示同类别的旧标题，也不自动重试。
      _entries.clear();
      _page = 0;
      more = false;
      error = deskFailure(failure);
    } finally {
      if (!_closed) {
        busy = false;
        notifyListeners();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    _entries.clear();
    super.dispose();
  }
}
