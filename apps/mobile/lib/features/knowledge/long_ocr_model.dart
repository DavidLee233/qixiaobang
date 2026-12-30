import 'dart:async';
import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import '../../core/resource.dart';
import 'document_import_repository.dart';
import 'long_ocr_task.dart';

/// 手动刷新与明确处置分离。写请求丢失回执后只允许先查状态，不猜测或自动补发。
class LongOcrModel extends ChangeNotifier {
  final DocumentImportRepository session;
  LongOcrTask? task;
  ExternalOcrOffer? _offer;
  ExternalOcrOffer? get offer => allowed('start') ? _offer : null;
  bool busy = false, loaded = false, _disposed = false;
  String? error;
  late final Timer _watch;

  LongOcrModel(Repository repository, String fileId)
      : session = DocumentImportRepository(repository, fileId, ocr: true) {
    _watch = Timer.periodic(const Duration(milliseconds: 300), (_) {
      if (!session.active) invalidate();
    });
  }

  void invalidate() {
    _watch.cancel();
    session.close();
    task = null;
    _offer = null;
    loaded = false;
    // 页面参数变化可能发生在构建期间，此时还需安全地撤销已打开的确认框。
    scheduleMicrotask(() {
      if (!_disposed) notifyListeners();
    });
  }

  bool allowed(String action) =>
      session.active &&
      !busy &&
      (action == 'read' ||
          loaded &&
              switch (action) {
                'start' => task == null || task!.restart,
                'cancel' => task != null && !task!.finished,
                'resume' => task?.resumable == true,
                _ => false
              });

  Future<void> request([String action = 'read']) async {
    // 普通恢复入口不能代替外部任务的再次授权，也不能隐式改走本地。
    if (action == 'resume' && task?.external == true) return;
    await _request(action);
  }

  /// 授权只对用户看到的选项或失败任务生效。恢复按原任务号、尝试号提交，
  /// 不要求有新建选项，更不能拿新选项的主机或令牌覆盖原服务。
  Future<void> startExternal(ExternalOcrOffer accepted) async {
    if (!identical(accepted, offer)) return;
    await _request('start', accepted: accepted);
  }

  Future<void> resumeExternal(LongOcrTask accepted) async {
    if (!accepted.external || !identical(accepted, task)) return;
    await _request('resume');
  }

  Future<void> _request(String action, {ExternalOcrOffer? accepted}) async {
    if (!allowed(action)) return;
    final api = session.repository, id = session.fileId, old = task;
    _offer = null;
    busy = true;
    error = null;
    notifyListeners();
    const root = '/document-ocr-jobs';
    try {
      if (!session.active) return;
      final data = action == 'read'
          ? await api.get('$root/$id')
          : action == 'start'
              ? await api.write('POST', root, {
                  'file_id': id,
                  'confirmed': true,
                  if (old != null) 'previous_job_id': old.id,
                  ...?accepted?.startFields,
                })
              : await api.write('POST', '$root/${old!.id}/$action', {
                  'confirmed': true,
                  'attempt': old.attempt,
                  if (action == 'resume' && old.external)
                    'external_authorized': true,
                });
      if (!session.active) return;
      final receipt = LongOcrTask.parseReceipt(data, id);
      final next = receipt.task;
      if (action == 'read') {
        if (next == null || next.restart) _offer = receipt.offer;
      } else {
        // 同一文件可能被另一台设备重开。写回执必须对应已确认的去向和操作，
        // 丢失或串任务时只允许手动查询，绝不补发可能计费的请求。
        final expectedHost =
            action == 'start' ? accepted?.host : old!.externalHost;
        if (next == null ||
            next.externalHost != expectedHost ||
            (action == 'start' ? next.id == old?.id : next.id != old!.id) ||
            action == 'resume' && next.attempt != old!.attempt + 1 ||
            action == 'cancel' &&
                (!next.finished || next.attempt != old!.attempt)) {
          throw const FormatException('Invalid OCR response');
        }
      }
      task = next;
      loaded = true;
    } catch (failure) {
      if (_disposed || !session.active) return;
      task = null;
      loaded = false;
      if (failure is ApiFailure && failure.status == 401) session.close();
      error = switch (failure is ApiFailure ? failure.code : null) {
        'ocr_route_changed'
            when failure is ApiFailure && failure.status == 409 =>
          action == 'resume'
              ? '外部识别服务配置已变化，无法继续原任务。请刷新进度，如需重开请先取消旧任务。'
              : '外部识别服务配置已变化，请刷新进度并重新核对服务地址和费用。',
        'ocr_user_limit' => '最多保留三份识别草稿，请先清理其他文件的草稿。',
        'ocr_invalid' => '请选择完整的扫描件 PDF。',
        'ocr_job_conflict' => '任务已变化，请刷新后核对进度。',
        'FILE_NOT_READY' => '原文件不可用，请返回文件列表检查。',
        'consent_withdrawn' => '处理授权已撤回，无法继续识别。',
        _ => action == 'read' ? '未取得识别进度，请检查连接后刷新。' : '操作结果尚未确认，请刷新进度后再决定是否重试。',
      };
    } finally {
      busy = false;
      if (!_disposed) notifyListeners();
    }
  }

  @override
  void dispose() {
    _disposed = true;
    invalidate();
    super.dispose();
  }
}
