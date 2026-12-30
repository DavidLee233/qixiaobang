import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'capability_admin_repository.dart';

/// 每次读取绑定代次与令牌；身份切换、销毁、切页后迟到结果不能覆盖当前界面。
/// 错误只显示本地中文与受限请求编号，避免服务端回显正文或秘密字段。
class CapabilityAdminModel extends ChangeNotifier {
  final CapabilityAdminRepository repository;
  CapabilityAccess? access;
  CapabilityScope scope = CapabilityScope.member;
  CapabilityKind kind = CapabilityKind.skill;
  CapabilitySlice<CapabilityItem>? catalog;
  bool loading = false, busy = false, needsRefresh = false;
  String? error;
  int _generation = 0;
  bool _closed = false;
  CapabilityAdminModel(this.repository);

  void _signal() {
    if (!_closed) notifyListeners();
  }

  void invalidate() {
    _generation++;
    access = null;
    catalog = null;
    error = null;
    loading = false;
    needsRefresh = true;
    _signal();
  }

  Future<void> load(
      {CapabilityScope? scope, CapabilityKind? kind, int page = 1}) async {
    if (_closed || busy) return;
    final generation = ++_generation;
    final token = repository.repository.api.token;
    bool current() =>
        !_closed &&
        generation == _generation &&
        repository.repository.api.token == token;
    this.scope = scope ?? this.scope;
    this.kind = kind ?? this.kind;
    catalog = null;
    access = null;
    loading = true;
    error = null;
    _signal();
    try {
      final allowed = await repository.access();
      if (!current()) return;
      if (!allowed.permits(this.scope)) this.scope = CapabilityScope.member;
      access = allowed;
      final result = await repository.catalog(this.kind, this.scope, page);
      if (!current()) return;
      catalog = result;
      needsRefresh = false;
    } catch (e) {
      if (current()) {
        error = capabilityError(e);
        if (e is ApiFailure && {401, 403}.contains(e.status)) access = null;
        needsRefresh = true;
      }
    } finally {
      if (current()) {
        loading = false;
        _signal();
      }
    }
  }

  bool get canWrite =>
      !_closed &&
      !loading &&
      !busy &&
      !needsRefresh &&
      access != null &&
      scope != CapabilityScope.member &&
      access!.permits(scope);

  /// 超时和 409 均不盲目重投。先刷新获取持久状态，再由操作者明确重新提交。
  Future<bool> mutate(Future<void> Function() write) async {
    if (!canWrite) return false;
    final generation = _generation;
    final token = repository.repository.api.token;
    bool current() =>
        !_closed &&
        generation == _generation &&
        repository.repository.api.token == token;
    busy = true;
    error = null;
    _signal();
    var succeeded = false;
    try {
      await write();
      succeeded = current();
    } catch (e) {
      if (current()) {
        error = capabilityError(e);
        needsRefresh = true;
        if (e is ApiFailure && {401, 403}.contains(e.status)) {
          access = null;
          catalog = null;
        }
      }
    } finally {
      busy = false;
      _signal();
    }
    if (succeeded) {
      await load(page: catalog?.page ?? 1);
      return !_closed && generation + 1 == _generation;
    }
    return false;
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    super.dispose();
  }
}

/// 版本正文只在平台页面读取；目录详情与版本分页任一失败均关闭写操作。
/// 版本自身的 catalog_version 是审核时所见快照，不能用刷新后的值悄悄覆盖。
class CapabilityVersionsModel extends ChangeNotifier {
  final CapabilityAdminRepository repository;
  CapabilityItem item;
  CapabilitySlice<CapabilityRevision>? versions;
  bool loading = false, busy = false, needsRefresh = true;
  String? error;
  int _generation = 0;
  bool _closed = false;
  CapabilityVersionsModel(this.repository, this.item);
  void _signal() {
    if (!_closed) notifyListeners();
  }

  void invalidate() {
    _generation++;
    versions = null;
    needsRefresh = true;
    _signal();
  }

  Future<void> load({int page = 1}) async {
    if (_closed || busy) return;
    final generation = ++_generation;
    final token = repository.repository.api.token;
    bool current() =>
        !_closed &&
        generation == _generation &&
        token == repository.repository.api.token;
    loading = true;
    versions = null;
    error = null;
    needsRefresh = true;
    _signal();
    try {
      final access = await repository.access();
      if (!current()) return;
      if (!access.platform) throw ApiFailure('无权限', status: 403);
      final details = await repository.details(item);
      if (!current()) return;
      final result = await repository.versions(details, page);
      if (!current()) return;
      item = details;
      versions = result;
      // 有并发修改时要求重新读取，避免详情与各版本混用不同时刻的令牌。
      if (result.items.any((v) => v.catalogVersion != details.catalogVersion)) {
        throw ApiFailure('目录版本已变化', status: 409);
      }
      needsRefresh = false;
    } catch (e) {
      if (current()) {
        versions = null;
        error = capabilityError(e);
      }
    } finally {
      if (current()) {
        loading = false;
        _signal();
      }
    }
  }

  bool get canWrite =>
      !_closed && !loading && !busy && !needsRefresh && versions != null;

  Future<bool> mutate(Future<void> Function() write) async {
    if (!canWrite) return false;
    final generation = _generation;
    final token = repository.repository.api.token;
    bool current() =>
        !_closed &&
        generation == _generation &&
        token == repository.repository.api.token;
    busy = true;
    error = null;
    _signal();
    var succeeded = false;
    try {
      await write();
      succeeded = current();
    } catch (e) {
      if (current()) {
        error = capabilityError(e);
        needsRefresh = true;
        if (e is ApiFailure && {401, 403}.contains(e.status)) versions = null;
      }
    } finally {
      busy = false;
      _signal();
    }
    if (succeeded) {
      await load(page: versions?.page ?? 1);
      return !_closed && generation + 1 == _generation;
    }
    return false;
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    super.dispose();
  }
}
