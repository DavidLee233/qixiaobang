import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'meeting_delivery_repository.dart';
import 'meeting_lifecycle_repository.dart';

/// 所见预览与一次公开确认绑定；丢回执后本页不重发创建，去“我的分享”核对。
class MeetingDeliveryModel extends ChangeNotifier {
  final MeetingDeliveryRepository repository;
  Json? _preview;
  String? _link, _shareId;
  String? error;
  bool includeTranscript = false, busy = false, publicationAttempted = false;
  bool _closed = false;
  int _generation = 0;
  MeetingDeliveryModel(this.repository);
  bool get active => !_closed && repository.active;
  Json? get preview => active ? _preview : null;
  String? get link => active ? _link : null;
  bool get canPublish =>
      active && !busy && preview != null && !publicationAttempted;
  bool get canRevoke => active && !busy && _shareId != null;
  bool get canPdf => active && !busy && preview != null;

  void selectTranscript(bool value) {
    if (!active || busy || value == includeTranscript) return;
    includeTranscript = value;
    _generation++;
    _preview = null;
    error = null;
    notifyListeners();
  }

  Future<void> load() async {
    if (!active || busy) return;
    final generation = ++_generation;
    busy = true;
    _preview = null;
    error = null;
    notifyListeners();
    try {
      final result = await repository.preview(includeTranscript);
      if (active && generation == _generation) _preview = result;
    } catch (failure) {
      if (active && generation == _generation) {
        error = meetingLifecycleError(failure);
      }
    } finally {
      busy = false;
      if (!_closed) notifyListeners();
    }
  }

  Future<void> publish(int days, {required bool confirmed}) async {
    if (!confirmed || !canPublish) return;
    final seen = _preview!, generation = _generation;
    publicationAttempted = true;
    busy = true;
    error = null;
    notifyListeners();
    try {
      final result = await repository.publish(seen, includeTranscript, days);
      if (active && generation == _generation) {
        _shareId = result['id'] as String;
        _link = result['link'] as String;
      }
    } catch (failure) {
      if (active && generation == _generation) {
        error =
            '${meetingLifecycleError(failure)}\n请在“我的分享”核对并撤销不需要的链接；本页不会重复创建。';
      }
    } finally {
      busy = false;
      if (!_closed) notifyListeners();
    }
  }

  Future<void> revoke({required bool confirmed}) async {
    if (!confirmed || !canRevoke) return;
    busy = true;
    error = null;
    notifyListeners();
    try {
      await repository.revoke(_shareId!);
      if (active) {
        _link = null;
        _shareId = null;
      }
    } catch (failure) {
      if (active) error = meetingLifecycleError(failure);
    } finally {
      busy = false;
      if (!_closed) notifyListeners();
    }
  }

  Future<Uint8List?> pdf({required bool confirmed}) async {
    if (!confirmed || !canPdf) return null;
    final seen = _preview!, generation = _generation;
    busy = true;
    error = null;
    notifyListeners();
    try {
      final result = await repository.pdf(seen, includeTranscript);
      return active && generation == _generation ? result : null;
    } catch (failure) {
      if (active && generation == _generation) {
        error = switch (failure) {
          ApiFailure(code: 'pdf_unsupported_character') =>
            '当前字体不支持部分字符，请使用会议文本导出。',
          ApiFailure(code: 'pdf_too_large') => '会议内容过大，请使用会议文本导出。',
          ApiFailure(code: 'pdf_font_unavailable') =>
            '中文导出字体暂不可用，请稍后重试或使用文本导出。',
          _ => meetingLifecycleError(failure),
        };
      }
      return null;
    } finally {
      busy = false;
      if (!_closed) notifyListeners();
    }
  }

  /// 进入后台后不沿用正文/公开令牌；撤销编号仍可本人显式操作，不重建链接。
  void clearPrivatePreview() {
    _generation++;
    _preview = null;
    _link = null;
    if (!_closed) notifyListeners();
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
