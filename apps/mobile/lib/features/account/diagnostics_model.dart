import 'dart:convert';

import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../../core/resource.dart';

/// 预览和提交共用同一份固定技术事件，不采集历史日志或设备资料。
/// 服务端先校验白名单；失败时不允许提交，写入失败不自动重试。
class DiagnosticsModel extends ChangeNotifier {
  final Repository repository;
  DiagnosticsModel(this.repository);
  static const _entries = [
    <String, dynamic>{'event': 'app_start'}
  ];
  bool busy = false, previewed = false;
  Object? error;
  Json? receipt;
  bool _closed = false;

  void signal() {
    if (!_closed) notifyListeners();
  }

  Future<void> preview() async {
    if (busy || receipt != null) return;
    busy = true;
    previewed = false;
    error = null;
    signal();
    try {
      final result = await repository.write(
          'POST', '/settings/diagnostics/preview', {'entries': _entries});
      if (result is! Map ||
          result['policy'] != 'technical_fields_only.v1' ||
          jsonEncode(result['entries']) != jsonEncode(_entries)) {
        throw ApiFailure('诊断预览与待提交内容不一致，请稍后重试');
      }
      previewed = true;
    } catch (e) {
      error = e;
    } finally {
      busy = false;
      signal();
    }
  }

  Future<void> submit() async {
    if (busy || !previewed || receipt != null) return;
    busy = true;
    error = null;
    signal();
    try {
      final result = await repository.write('POST', '/settings/diagnostics',
          {'entries': _entries, 'confirmed': true});
      if (result is! Map ||
          result['status'] != 'received' ||
          result['id'] is! String ||
          (result['id'] as String).isEmpty) {
        throw ApiFailure('未取得有效诊断回执，请勿连续提交，请联系管理员核对');
      }
      receipt = Map<String, dynamic>.from(result);
    } catch (e) {
      error = e;
    } finally {
      busy = false;
      signal();
    }
  }

  @override
  void dispose() {
    _closed = true;
    super.dispose();
  }
}
