import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'report_archive_repository.dart';
import 'report_delivery_model.dart';
import 'report_delivery_repository.dart';

/// 归档状态仅存页面内存。历史不缓存正文，当前正文由既有交付Model管理；
/// 后台、关闭、身份变化均清正文并拒绝迟到结果。写入一次后保留核对提示，
/// 刷新列表不会恢复提交按钮，避免把未知回执当作失败重放。
class ReportArchiveModel extends ChangeNotifier {
  final ReportArchiveRepository repository;
  ReportDeliveryModel? _delivery;
  ReportArchiveListing? _listing;
  String? error, outcome;
  bool busy = false, archiveAttempted = false;
  bool _closed = false, _suspended = false;
  int _generation = 0;
  ReportArchiveModel(this.repository);

  bool get active {
    if (_closed) return false;
    if (!repository.active) {
      _delivery?.dispose();
      _delivery = null;
      _listing = null;
      return false;
    }
    return true;
  }

  ReportArchiveListing? get listing => active && !_suspended ? _listing : null;
  ReportDeliveryPreview? get preview =>
      active && !_suspended ? _delivery?.preview : null;
  bool get canLoad => active && !_suspended && !busy;
  bool get canPreview =>
      canLoad &&
      !archiveAttempted &&
      repository.currentVersion != null &&
      (_delivery?.canLoad ?? true);
  bool get canArchive => canPreview && preview != null;

  /// 代次比取消更严格：即使测试替身/传输不响应取消也不能接受旧回执，
  /// 旧finally不许清除恢复前台后新请求的busy状态。
  Future<void> _perform(Future<void> Function() action,
      {bool writing = false}) async {
    final generation = _generation;
    busy = true;
    error = null;
    notifyListeners();
    try {
      await action();
    } catch (failure) {
      if (active && !_suspended && generation == _generation) {
        error = writing
            ? '${_archiveFailure(failure)}\n归档结果请刷新历史核对，本页不会重复提交。'
            : reportDeliveryError(failure);
      }
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        notifyListeners();
      }
    }
  }

  Future<void> load({int page = 1}) async {
    if (!canLoad) return;
    final generation = _generation;
    _listing = null;
    await _perform(() async {
      final value = await repository.list(page: page);
      if (active && !_suspended && generation == _generation) _listing = value;
    });
  }

  Future<void> loadPreview() async {
    if (!canPreview) return;
    _delivery ??=
        ReportDeliveryModel(repository.delivery(repository.currentVersion!));
    final delivery = _delivery!;
    delivery.resume();
    final generation = _generation;
    await _perform(() async {
      await delivery.load();
      if (active && !_suspended && generation == _generation) {
        error = delivery.error;
      }
    });
  }

  Future<void> archive({required bool confirmed}) async {
    if (!confirmed || !canArchive) return;
    final seen = preview!;
    final generation = _generation;
    archiveAttempted = true;
    outcome = '归档请求已尝试，请刷新历史核对；本页不会重复提交。';
    await _perform(() async {
      await repository.archive(seen, confirmed: true);
      if (active && !_suspended && generation == _generation) {
        outcome = '归档成功，请刷新历史查看。相同版本和内容仅保留一份归档。';
      }
    }, writing: true);
    // 成功、失败和未知均移除正文。服务端已经收到的请求不能靠取消撤回。
    if (!_closed && generation == _generation) {
      _delivery?.clearPrivatePreview();
      notifyListeners();
    }
  }

  /// 只接收当前列表中的可用项；列表不是授权凭据，后续交付仍逐次验源。
  /// 原仓储永久失效后禁止创建新身份的交付仓储，所选版本不自动升级。
  ReportDeliveryRepository? select(ReportArchiveItem item) {
    if (!canLoad ||
        !item.available ||
        !(listing?.items.contains(item) ?? false)) {
      return null;
    }
    final selected = repository.delivery(item.version, archived: true);
    // 交付页持有独立仓储；父页在导航期间停止接收与发起私有请求，
    // 不能让旧初始化、取消回执或后台resume重新填充被覆盖页面的正文。
    _generation++;
    _suspended = true;
    _delivery?.clearPrivatePreview();
    repository.cancelPending();
    notifyListeners();
    return selected;
  }

  void clearPrivateState() {
    _generation++;
    _suspended = true;
    busy = false;
    _listing = null;
    error = null;
    _delivery?.clearPrivatePreview();
    repository.cancelPending();
    if (!_closed) notifyListeners();
  }

  /// 回前台不自动加载/提交；用户须重新预览，旧确认框中的对象已经失效。
  void resume() {
    if (_closed) return;
    _suspended = false;
    _delivery?.resume();
    if (active) notifyListeners();
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    _listing = null;
    _delivery?.dispose();
    _delivery = null;
    repository.close();
    super.dispose();
  }
}

/// 写请求失败与回执丢失均不建议直接重试；先通过只读历史核对事实。
String _archiveFailure(Object failure) => switch (failure) {
      ApiFailure(status: 401) => '登录已失效，请重新登录后核对历史归档。',
      ApiFailure(status: 403) ||
      ApiFailure(status: 404) ||
      ApiFailure(status: 410) =>
        '报告或原来源、授权已不可用，归档回执未确认。',
      ApiFailure(status: 409) => '报告版本、内容或来源已变化，请返回详情核对。',
      FormatException() => '归档回执格式或内容无法核对，结果尚未确认。',
      _ => '归档请求未能确认结果。',
    };
