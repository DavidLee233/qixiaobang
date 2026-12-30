import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'meeting_lifecycle_repository.dart';

/// 页面冻结身份/端点，读取版本后才允许逐次授权。未知POST只能手动查询；
/// 即使查询为空也不推断迟到写入永不提交，避免重复授权及未来收费意图。
class MeetingMemoryModel extends ChangeNotifier {
  final MeetingLifecycleRepository repository;
  Json? _meeting;
  List<Json> _candidates = [];
  bool busy = false, confirmed = false, uncertain = false, loaded = false;
  bool _closed = false;
  int? _requestedVersion;
  int _generation = 0;
  String? error;

  MeetingMemoryModel(this.repository);
  bool get active {
    if (!_closed && repository.active) return true;
    _meeting = null;
    _candidates = [];
    confirmed = false;
    return false;
  }

  List<Json> get candidates => active ? List.unmodifiable(_candidates) : [];
  bool get canAuthorize =>
      active &&
      !busy &&
      loaded &&
      !uncertain &&
      confirmed &&
      _meeting?['status'] == 'succeeded' &&
      _candidates.isEmpty;
  int? get version => active ? (_meeting?['version'] as int?) : null;
  bool _current(int value) => active && value == _generation;
  void _signal() {
    if (!_closed) notifyListeners();
  }

  List<Json> _rows(Json result) {
    return [result].map((row) {
      if (row['id'] is! String ||
          !RegExp(r'^[A-Za-z0-9-]{1,36}$').hasMatch(row['id'] as String) ||
          row['version'] is! int ||
          row['version'] < 1 ||
          !const {
            'queued',
            'pending',
            'accepted',
            'rejected',
            'suppressed',
            'unsupported',
            'stale'
          }.contains(row['status'])) {
        throw const FormatException('Invalid meeting candidate');
      }
      // 页面不保留或显示事实/转写正文，逐条核对在原候选页完成。
      return <String, dynamic>{
        'id': row['id'],
        'version': row['version'],
        'status': row['status']
      };
    }).toList();
  }

  Future<void> load() async {
    if (!active || busy) return;
    final generation = ++_generation;
    busy = true;
    loaded = false;
    confirmed = false;
    _meeting = null;
    _candidates = [];
    error = null;
    _signal();
    try {
      final meeting = await repository.read();
      if (!_current(generation)) return;
      if (meeting['status'] != 'succeeded') {
        throw ApiFailure('会议尚未完成，不能提取记忆。', status: 409);
      }
      List<Json> rows;
      try {
        rows = _rows(await repository
            .memoryCandidates(_requestedVersion ?? meeting['version'] as int));
      } on ApiFailure catch (failure) {
        // 仅此来源已通过GET验证后的候选查询404表示尚无候选。会议详情404、
        // 权限/网络/坏格式绝不能误当空列表以重新授权。
        if (failure.status != 404 || failure.code != 'candidate_not_found') {
          rethrow;
        }
        rows = [];
      }
      if (!_current(generation)) return;
      _meeting = meeting;
      _candidates = rows;
      loaded = true;
      if (rows.isNotEmpty) uncertain = false;
    } catch (failure) {
      if (_current(generation)) error = meetingLifecycleError(failure);
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  Future<bool> authorize() async {
    if (!canAuthorize) return false;
    final sourceVersion = version!;
    _requestedVersion = sourceVersion;
    final generation = ++_generation;
    busy = true;
    confirmed = false;
    error = null;
    _signal();
    try {
      final rows =
          _rows(await repository.authorizeMemoryCandidates(sourceVersion));
      if (!_current(generation)) return false;
      if (rows.isEmpty) {
        throw const FormatException('Missing candidate receipt');
      }
      _candidates = rows;
      return true;
    } catch (failure) {
      if (_current(generation)) {
        uncertain = true;
        loaded = false;
        _meeting = null;
        _candidates = [];
        error = meetingLifecycleError(failure);
      }
      return false;
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        _signal();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    ++_generation;
    _meeting = null;
    _candidates = [];
    repository.close();
    super.dispose();
  }
}
