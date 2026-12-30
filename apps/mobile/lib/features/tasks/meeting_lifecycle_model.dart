import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'meeting_lifecycle_repository.dart';

class MeetingLifecycleTicket {
  final int generation, version;
  const MeetingLifecycleTicket(this.generation, this.version);
}

/// Only an acknowledged server version enables mutations. Ambiguous results
/// invalidate that version until a deliberate read, never an automatic replay.
class MeetingLifecycleModel extends ChangeNotifier {
  final MeetingLifecycleRepository repository;
  Json? _task;
  String? _preview;
  String? error;
  bool busy = false, requiresRefresh = true, deleted = false;
  bool _closed = false;
  int _generation = 0;
  int _previewGeneration = 0;

  MeetingLifecycleModel(this.repository);
  bool get active => !_closed && repository.active;
  Json? get task => active ? _task : null;
  String? get preview => active ? _preview : null;
  String get title => task?['title'] as String? ?? '';
  String get status => task?['status'] as String? ?? '';
  int get version => task?['version'] as int? ?? 0;
  bool get ready =>
      active && !busy && !requiresRefresh && !deleted && task != null;
  bool get canRename =>
      ready &&
      task?['execution_status'] != 'unknown' &&
      {'blocked', 'failed', 'cancelled', 'succeeded'}.contains(status);
  bool get canDelete => ready;
  bool get canExport => ready && status == 'succeeded';
  MeetingLifecycleTicket? get ticket =>
      ready ? MeetingLifecycleTicket(_generation, version) : null;
  bool matches(MeetingLifecycleTicket value) =>
      ready && value.generation == _generation && value.version == version;

  bool _current(int generation) => active && generation == _generation;
  void _signal() {
    if (!_closed) notifyListeners();
  }

  void _forget() {
    _previewGeneration++;
    _task = null;
    _preview = null;
    requiresRefresh = true;
  }

  Future<void> load() async {
    if (!active || busy || deleted) return;
    final generation = ++_generation;
    busy = true;
    error = null;
    _forget();
    _signal();
    try {
      final value = await repository.read();
      if (_current(generation)) {
        _task = value;
        requiresRefresh = false;
      }
    } catch (failure) {
      if (_current(generation)) error = meetingLifecycleError(failure);
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        if (!active) _forget();
        _signal();
      }
    }
  }

  Future<bool> rename(String name, {MeetingLifecycleTicket? expected}) async {
    final value = name.trim();
    if (!canRename || (expected != null && !matches(expected))) return false;
    if (value.isEmpty ||
        value.runes.length > 100 ||
        RegExp(r'[\x00-\x1f\x7f]').hasMatch(value)) {
      error = '会议名称须为 1–100 个字符，不能含换行或控制字符。';
      _signal();
      return false;
    }
    return _mutate(() async {
      final previousVersion = version;
      final result = await repository.rename(version, value);
      if (result['version'] != previousVersion + 1 ||
          result['title'] != value) {
        throw const FormatException('Invalid rename acknowledgement');
      }
      return result;
    });
  }

  Future<bool> delete(
      {required bool confirmed, MeetingLifecycleTicket? expected}) async {
    if (!confirmed || !canDelete || (expected != null && !matches(expected))) {
      return false;
    }
    return _mutate(() async {
      await repository.delete(version);
      return null;
    }, deleting: true);
  }

  Future<bool> _mutate(Future<Json?> Function() action,
      {bool deleting = false}) async {
    final generation = ++_generation;
    busy = true;
    error = null;
    _preview = null;
    _signal();
    try {
      final result = await action();
      if (!_current(generation)) return false;
      _task = result;
      deleted = deleting;
      requiresRefresh = deleting;
      return true;
    } catch (failure) {
      if (_current(generation)) {
        error = meetingLifecycleError(failure);
        _forget();
      }
      return false;
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        if (!active) _forget();
        _signal();
      }
    }
  }

  Future<bool> loadExport() async {
    if (!canExport) return false;
    final generation = ++_generation;
    final previewGeneration = ++_previewGeneration;
    busy = true;
    error = null;
    _preview = null;
    _signal();
    try {
      final content = await repository.export();
      if (!_current(generation) || previewGeneration != _previewGeneration) {
        return false;
      }
      _preview = content;
      return true;
    } catch (failure) {
      if (_current(generation)) {
        error = meetingLifecycleError(failure);
        _forget();
      }
      return false;
    } finally {
      if (!_closed && generation == _generation) {
        busy = false;
        if (!active) _forget();
        _signal();
      }
    }
  }

  void clearPreview() {
    _previewGeneration++;
    _preview = null;
    _signal();
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    _forget();
    repository.close();
    super.dispose();
  }
}
