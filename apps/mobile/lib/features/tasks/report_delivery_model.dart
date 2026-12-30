import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'report_delivery_repository.dart';

/// 正文、令牌只存页面内存。所见版本冲突必须返回详情重开；刷新不改变版本。
/// 发布请求一旦发出，即使丢回执也不在本页重发，需本人去分享列表核对。
class ReportDeliveryModel extends ChangeNotifier {
  final ReportDeliveryRepository repository;
  ReportDeliveryPreview? _preview;
  String? _link, _shareId;
  String? error;
  bool busy = false, publicationAttempted = false, requiresReopen = false;
  bool _closed = false, _suspended = false;
  int _generation = 0;
  ReportDeliveryModel(this.repository);

  bool get active {
    if (_closed) return false;
    if (!repository.active) {
      _preview = null;
      _link = null;
      _shareId = null;
      return false;
    }
    return true;
  }

  ReportDeliveryPreview? get preview => active ? _preview : null;
  String? get link => active ? _link : null;
  bool get canLoad => active && !_suspended && !busy && !requiresReopen;
  bool get canExport => canLoad && preview != null;
  bool get canPublish => canExport && !publicationAttempted;
  bool get canRevoke => active && !busy && _shareId != null;

  /// 统一处理异步代次与忙状态，进入后台或释放后的结果永远不能交付。
  Future<T?> _perform<T>(Future<T> Function() action,
      {bool publishing = false, void Function(T)? accept}) async {
    final generation = _generation;
    busy = true;
    error = null;
    notifyListeners();
    try {
      final result = await action();
      if (!active || generation != _generation) return null;
      accept?.call(result);
      return result;
    } catch (failure) {
      if (active && generation == _generation) {
        if (failure is ApiFailure &&
            (failure.status == 409 ||
                failure.status == 410 ||
                failure.status == 401 ||
                failure.status == 403 ||
                failure.status == 404 ||
                failure.code == 'report_archive_unavailable' ||
                failure.code == 'report_version_unavailable' ||
                failure.code == 'report_preview_changed')) {
          requiresReopen = true;
          _preview = null;
          _link = null;
        }
        error =
            '${reportDeliveryError(failure)}${publishing ? '\n请在“我的分享”核对并撤销不需要的链接；本页不会重复创建。' : ''}';
      }
      return null;
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        notifyListeners();
      }
    }
  }

  Future<void> load() async {
    if (!canLoad) return;
    _preview = null;
    await _perform(repository.preview, accept: (value) => _preview = value);
  }

  Future<void> publish(int days, {required bool confirmed}) async {
    if (!confirmed || !canPublish || ![1, 7, 30].contains(days)) return;
    final seen = _preview!;
    publicationAttempted = true;
    await _perform(() => repository.publish(seen, days), publishing: true,
        accept: (value) {
      _shareId = value['id'] as String;
      _link = value['link'] as String;
    });
  }

  Future<void> revoke({required bool confirmed}) async {
    if (!confirmed || !canRevoke) return;
    await _perform(() async {
      await repository.revoke(_shareId!);
      return true;
    }, accept: (_) {
      _shareId = null;
      _link = null;
    });
  }

  Future<Uint8List?> exportFile(ReportExportFormat format,
      {required bool confirmed}) async {
    if (!confirmed || !canExport) return null;
    final seen = _preview!;
    final generation = _generation;
    final bytes = await _perform(() => repository.download(seen, format));
    return active && generation == _generation ? bytes : null;
  }

  void clearPrivatePreview() {
    _generation++;
    _suspended = true;
    busy = false;
    _preview = null;
    _link = null;
    repository.cancelPending();
    if (!_closed) notifyListeners();
  }

  void resume() {
    if (_closed) return;
    _suspended = false;
    if (active) notifyListeners();
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    _preview = null;
    _link = null;
    _shareId = null;
    repository.close();
    super.dispose();
  }
}

String reportDeliveryError(Object failure) => switch (failure) {
      ApiFailure(code: 'report_not_ready') => '报告尚未完成或已不可用，请返回详情检查。',
      ApiFailure(status: 410) ||
      ApiFailure(code: 'report_archive_unavailable') ||
      ApiFailure(code: 'report_version_unavailable') =>
        '该归档的原来源或授权已失效，请刷新历史核对，不会自动改为最新版本。',
      ApiFailure(code: 'report_preview_changed') ||
      ApiFailure(status: 409) =>
        '报告或来源已变化，请返回报告详情重新打开所需版本。',
      ApiFailure(code: 'invalid_report_document') => '报告内容暂不符合交付要求，请返回详情核对。',
      ApiFailure(code: 'report_document_too_large') => '报告内容过大，暂不能导出或分享。',
      ApiFailure(code: 'pdf_unsupported_character') => '当前字体不支持部分字符，请改用文本导出。',
      ApiFailure(code: 'pdf_too_large') => 'PDF 内容过大，请改用文本导出。',
      ApiFailure(code: 'pdf_font_unavailable') => '中文导出字体暂不可用，请稍后重试或改用文本导出。',
      ApiFailure(status: 401) => '登录已失效，请重新登录后打开报告。',
      ApiFailure(status: 403) ||
      ApiFailure(status: 404) =>
        '报告不可用或没有访问权限，请返回详情核对。',
      FormatException() => '报告响应格式不符合要求，未交付内容，请稍后重试。',
      _ => '报告请求未完成，请检查网络后重试。',
    };
