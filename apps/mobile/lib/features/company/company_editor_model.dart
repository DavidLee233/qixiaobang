import 'dart:convert';
import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import 'company_editor_repository.dart';
import 'company_fields.dart';

class CompanyVoiceTicket {
  final String field, original;
  final int generation, revision;
  const CompanyVoiceTicket(
      this.field, this.original, this.generation, this.revision);
}

/// 企业档案编辑状态机。字段回填、当前步骤保存、共享发布是三个独立意图。
/// 语音只返还待核对文本；不把转写当已确认事实、不修改私人记忆或默认授权。
class CompanyEditorModel extends ChangeNotifier {
  final CompanyEditorBackend backend;
  final _values = <String, String>{
    for (final g in companySteps)
      for (final k in g.keys) k: ''
  };
  final _revisions = <String, int>{};
  int step = 0, draftVersion = 0, profileVersion = 0;
  int _generation = 0;
  bool loading = true,
      busy = false,
      loaded = false,
      uncertain = false,
      _closed = false;
  String? error, notice;
  CompanyVoiceTicket? _voice;
  bool _positionEdited = false;
  String? _positionRecovery;
  String? get positionRecovery => active ? _positionRecovery : null;
  CompanyEditorModel(this.backend);
  bool get active {
    if (!_closed && backend.active) return true;
    _values.updateAll((_, value) => '');
    _voice = null;
    _positionRecovery = null;
    return false;
  }

  bool get voicePending => _voice != null && active;
  bool get canSave =>
      active && loaded && !loading && !busy && !voicePending && !uncertain;
  Map<String, String> get values =>
      active ? Map.unmodifiable(_values) : const {};
  void _signal() {
    if (!_closed) notifyListeners();
  }

  bool _current(int generation) => active && _generation == generation;
  int _version(dynamic value) {
    if (value is! int || value < 0) throw const FormatException();
    return value;
  }

  Map<String, String> _fields(dynamic value) {
    if (value is! Map ||
        value.keys.any((k) => k is! String || companyFieldLabel(k) == null) ||
        value.values
            .any((v) => v is! String || v.runes.length > companyFieldLimit)) {
      throw const FormatException();
    }
    return Map<String, String>.from(value);
  }

  Future<void> load({bool useLocal = true}) async {
    if (!active || busy || voicePending) return;
    final generation = ++_generation;
    loading = true;
    loaded = false;
    error = notice = null;
    _positionRecovery = null;
    _signal();
    try {
      final remote = await backend.readDraft();
      if (!_current(generation)) return;
      final profile = await backend.readProfile();
      if (!_current(generation)) return;
      final version = _version(remote['version']);
      final steps = remote['steps'];
      if (steps is! Map ||
          steps.keys.any((k) => !{'1', '2', '3', '4'}.contains(k))) {
        throw const FormatException();
      }
      final fields = <String, String>{};
      for (final group in steps.entries) {
        final parsed = _fields(group.value);
        if (parsed.keys.any((k) =>
            !companySteps[int.parse(group.key as String) - 1].containsKey(k))) {
          throw const FormatException();
        }
        fields.addAll(parsed);
      }
      // 岗位为成员个人字段，服务端不放进共享steps；不能用空白覆盖已保存岗位。
      fields['position'] =
          remote['position'] is String ? remote['position'] as String : '';
      _fields(fields);
      if (useLocal) {
        final raw = await backend.readLocal();
        if (!_current(generation)) return;
        if (raw != null) {
          if (utf8.encode(raw).length > 400 * 1024) {
            throw const FormatException();
          }
          final local = jsonDecode(raw);
          if (local is! Map ||
              local['schema_version'] != 2 ||
              local['draft_version'] is! int) {
            throw const FormatException();
          }
          final saved = _fields(local['values']);
          if (local['draft_version'] == version) {
            // 企业版本不能证明个人岗位没变；旧岗位须单独确认才能恢复。
            final position = saved.remove('position');
            if (position != null && position != fields['position']) {
              _positionRecovery = position;
              notice = '本机有不同的岗位草稿，已保留服务端当前岗位；需要时请单独核对恢复。';
            }
            fields.addAll(saved);
          } else {
            notice = '本机草稿对应旧版本，已保留原记录并使用服务端资料；请核对后编辑。';
          }
        }
      }
      if (!_current(generation)) return;
      draftVersion = version;
      profileVersion = _version(profile['version']);
      _values.updateAll((key, _) => fields[key] ?? '');
      _revisions.clear();
      _positionEdited = false;
      loaded = true;
      uncertain = false;
    } catch (_) {
      if (_current(generation)) error = '企业资料或本机草稿暂不可读，请重试；也可确认后只读取服务端资料。';
    } finally {
      if (_current(generation)) {
        loading = false;
        _signal();
      }
    }
  }

  void edit(String key, String text) {
    if (!active || !loaded || busy || companyFieldLabel(key) == null) return;
    _values[key] = text;
    if (key == 'position') {
      _positionEdited = true;
      _positionRecovery = null;
    }
    _revisions[key] = (_revisions[key] ?? 0) + 1;
  }

  CompanyVoiceTicket? beginVoice(String field) {
    if (!canSave || companyFieldLabel(field) == null) return null;
    final ticket = CompanyVoiceTicket(
        field, _values[field]!, _generation, _revisions[field] ?? 0);
    _voice = ticket;
    error = null;
    _signal();
    return ticket;
  }

  bool applyVoice(CompanyVoiceTicket ticket, String text,
      {bool append = false}) {
    if (!active ||
        !identical(_voice, ticket) ||
        ticket.generation != _generation ||
        (_revisions[ticket.field] ?? 0) != ticket.revision) {
      if (active) {
        error = '字段已变化，未覆盖现有文字，请重新录入。';
        _signal();
      }
      return false;
    }
    final value = append && ticket.original.trim().isNotEmpty
        ? '${ticket.original}\n${text.trim()}'
        : text.trim();
    if (text.trim().isEmpty || value.runes.length > companyFieldLimit) {
      error = '字段须为不超过4000字的非空文本，请返回修改；没有截断原文。';
      _signal();
      return false;
    }
    edit(ticket.field, value);
    notice = '语音文字已回填，请核对后保存草稿；尚未发布。';
    _signal();
    return true;
  }

  void finishVoice(CompanyVoiceTicket ticket) {
    if (identical(_voice, ticket)) {
      _voice = null;
      _signal();
    }
  }

  void voiceCleanupUncertain() {
    if (active) {
      notice = '文字已回填；转写恢复记录清理尚未确认。原任务保留，请勿重复提交转写。';
      _signal();
    }
  }

  void move(int value) {
    if (canSave && value >= 0 && value < companySteps.length) {
      step = value;
      error = null;
      _signal();
    }
  }

  String _local(int version, Map<String, String> snapshot) => jsonEncode(
      {'schema_version': 2, 'draft_version': version, 'values': snapshot});
  Future<bool> save({bool publish = false}) async {
    if (!canSave) return false;
    final snapshot = Map<String, String>.from(_values);
    if (snapshot.values.any((v) => v.runes.length > companyFieldLimit) ||
        (publish &&
            ['full_name', 'industry']
                .any((k) => snapshot[k]!.trim().isEmpty))) {
      error = '每个字段最多4000字；发布前请填写企业全称与行业。';
      _signal();
      return false;
    }
    final generation = _generation;
    busy = true;
    error = notice = null;
    _signal();
    bool sent = false;
    try {
      await backend.writeLocal(_local(draftVersion, snapshot));
      if (!_current(generation)) return false;
      sent = true;
      final result = await backend.saveStep(step + 1, draftVersion, {
        for (final key in companySteps[step].keys)
          if (key != 'position' || _positionEdited) key: snapshot[key]!.trim()
      });
      if (!_current(generation)) return false;
      final next = _version(result['version']);
      if (next != draftVersion + 1) throw const FormatException();
      draftVersion = next;
      if (step == 0) _positionEdited = false;
      await backend.writeLocal(_local(next, snapshot));
      if (!_current(generation)) return false;
      if (publish) {
        final published = await backend.publish(draftVersion, profileVersion);
        if (!_current(generation)) return false;
        final version = _version(published['version']);
        if (version != profileVersion + 1) throw const FormatException();
        profileVersion = version;
      }
      notice = publish ? '服务端已发布企业资料' : '草稿已保存到服务端';
      return true;
    } catch (failure) {
      if (_current(generation)) {
        uncertain = sent;
        error = failure is ApiFailure
            ? failure.message
            : sent
                ? '保存结果尚未确认，请先读取服务端核对；不会自动重复提交。'
                : '本机草稿未确认保存，未提交服务端。';
      }
      return false;
    } finally {
      if (_current(generation)) {
        busy = false;
        _signal();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    ++_generation;
    _voice = null;
    _values.clear();
    backend.close();
    super.dispose();
  }
}
