import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../matters/matter_card.dart';
import 'action_evidence.dart';
import 'action_repository.dart';

/// 截止日是北京日历日期，不是 UTC 时间戳。先求北京的年月日，再用
/// UTC 日期做日历加减，避免设备时区或夏令时改变延期下限。
DateTime beijingToday([DateTime? instant]) {
  final now = (instant ?? DateTime.now()).toUtc().add(const Duration(hours: 8));
  return DateTime.utc(now.year, now.month, now.day);
}

String dateText(DateTime day) => day.toIso8601String().substring(0, 10);

DateTime earliestDue(String? previous, {DateTime? now}) {
  final today = beijingToday(now);
  if (previous == null) return today;
  final next =
      DateTime.parse('${previous}T00:00:00Z').add(const Duration(days: 1));
  return next.isAfter(today) ? next : today;
}

bool validDue(String value, DateTime earliest) {
  if (!RegExp(r'^\d{4}-\d{2}-\d{2}$').hasMatch(value)) return false;
  final day = DateTime.tryParse('${value}T00:00:00Z');
  return day != null && dateText(day) == value && !day.isBefore(earliest);
}

const confirmedEvents = {
  'submit',
  'accept',
  'return',
  'extend',
  'cancel',
  'reassign'
};

/// 单次派发或单个行动的上下文。读取、刷新和写入互斥，界面只采用已确认
/// 的服务端状态。操作时锁定行动版本，失败不会在其他版本上自动重做。
class ActionModel extends ChangeNotifier {
  final ActionRepository repository;
  final ActionOrigin? origin;
  String? _id;
  ActionModel.dispatch(this.repository, ActionOrigin source) : origin = source;
  ActionModel.existing(this.repository, String id)
      : _id = id,
        origin = null;

  List<Assignee> people = const [];
  ActionDetail? detail;
  bool busy = false, conflict = false, _closed = false;
  String? error;
  Json? _pending;

  bool get active {
    if (!_closed && repository.active) return true;
    _clear();
    return false;
  }

  bool get creating => _id == null;
  // 文件选择和系统保存框独立于行动读写，返回时也要清空换号前的详情与表单。
  void checkSession() {
    if (!active) _signal();
  }

  bool get retryable => active && _pending != null;
  bool get ready => active && !busy && !conflict && !retryable;

  void _clear() {
    detail = null;
    people = const [];
    _pending = null;
    error = null;
  }

  void _signal() {
    if (!_closed) notifyListeners();
  }

  Future<void> load() async {
    if (!active || busy || retryable || (creating && conflict)) return;
    _clear();
    busy = true;
    _signal();
    try {
      if (creating) {
        final items = await repository.assignees(origin!);
        if (active) people = items;
      } else {
        final result = await repository.read(_id!);
        if (active) {
          detail = result;
          conflict = false;
        }
      }
    } catch (e) {
      if (active) {
        error = e is ApiFailure ? e.message : '行动加载失败';
        conflict = e is ApiFailure && e.status == 409;
      }
    } finally {
      busy = false;
      _signal();
    }
  }

  bool _warn(String message) {
    error = message;
    _signal();
    return false;
  }

  /// 每次打开转派都重新取候选，名单仅在当前会话、行动版本内有效。
  /// 查不到候选时保留行动；权限撤回则清空详情，状态冲突重新读取，不自动转派。
  Future<bool> loadReplacements() async {
    final item = detail;
    if (!ready || item == null || !item.operations.contains('reassign')) {
      return false;
    }
    people = const [];
    busy = true;
    error = null;
    _signal();
    try {
      final candidates = await repository.replacements(item);
      if (!active || detail != item) return false;
      people = candidates;
      if (people.isEmpty) return _warn('暂无其他在职成员可接手行动');
      return true;
    } catch (e) {
      if (!active) return false;
      final status = e is ApiFailure ? e.status : null;
      if (const {401, 403, 404, 410}.contains(status)) _clear();
      if (status == 409) {
        busy = false;
        await load();
        if (!active || detail == null) return false;
      }
      error = e is ApiFailure ? e.message : '转派名单加载失败，请重新选择转派行动';
      return false;
    } finally {
      busy = false;
      _signal();
    }
  }

  Future<bool> dispatch(
      {required String title,
      required String assigneeId,
      required String criteria,
      required String dueDate,
      required bool confirmed}) async {
    if (!ready || !creating || !confirmed) return false;
    if (title.trim().isEmpty || title.trim().runes.length > 100) {
      return _warn('请填写 1 至 100 字的行动标题');
    }
    if (!people.any((p) => p.id == assigneeId)) return _warn('请选择在职负责人');
    if (!validDue(dueDate, earliestDue(null))) return _warn('截止日期不能早于北京时间今天');
    if (criteria.trim().isEmpty || criteria.trim().runes.length > 2000) {
      return _warn('请填写 1 至 2000 字的验收标准');
    }
    return _start({
      'matter_id': origin!.id,
      'matter_version': origin!.version,
      'title': title.trim(),
      'assignee_id': assigneeId,
      'criteria': criteria.trim(),
      'due_date': dueDate,
      'confirmed': true,
    });
  }

  /// 表单绑定打开时的版本。只投影本次操作允许的字段，例如提交验收
  /// 只带凭证，进度仍由服务端保留，直到派发人验收通过才变为 100%。
  Future<bool> event(String operation,
      {required int version,
      required String note,
      int? progress,
      String? evidence,
      EvidenceDocument? attachment,
      String? assigneeId,
      String? dueDate,
      bool confirmed = false}) async {
    final current = detail;
    if (!ready ||
        current == null ||
        version != current.version ||
        !current.operations.contains(operation)) {
      return false;
    }
    if (confirmedEvents.contains(operation) && !confirmed) {
      return _warn('请确认本次操作');
    }
    if (note.trim().isEmpty || note.trim().runes.length > 2000) {
      return _warn('请填写 1 至 2000 字的操作说明');
    }
    if (operation == 'progress' &&
        (progress == null ||
            progress < 1 ||
            progress > 99 ||
            progress < current.progress)) {
      return _warn('进度须为 1 至 99 的整数，且不能低于当前进度');
    }
    if (operation == 'submit' &&
        (evidence == null ||
            evidence.trim().isEmpty ||
            evidence.trim().runes.length > 2000)) {
      return _warn('请填写 1 至 2000 字的完成凭证');
    }
    if (operation == 'extend' &&
        !validDue(dueDate ?? '', earliestDue(current.dueDate))) {
      return _warn('新截止日须晚于原截止日，且不能早于北京时间今天');
    }
    if (operation == 'reassign' &&
        (assigneeId == current.assigneeId ||
            !people.any((p) => p.id == assigneeId))) {
      return _warn('请选择其他在职成员接手行动');
    }
    return _start({
      'operation': operation,
      'version': version,
      'note': note.trim(),
      if (operation == 'progress') 'progress': progress,
      if (operation == 'submit') 'evidence': evidence!.trim(),
      if (operation == 'submit' && attachment != null)
        'attachment_id': attachment.id,
      if (operation == 'reassign') 'assignee_id': assigneeId,
      if (operation == 'extend') 'due_date': dueDate,
      if (confirmedEvents.contains(operation)) 'confirmed': true,
    });
  }

  Future<bool> _start(Json fields) {
    _pending = {...fields, 'request_key': matterKey()};
    return retry();
  }

  /// 未知结果只允许用户明确用同键同正文重试。409 不重放，事件立即
  /// 重读最新权限和版本；派发冲突回到事项重查批准状态，可先查看关联行动。
  Future<bool> retry() async {
    final body = _pending;
    if (!active || body == null || busy) return false;
    busy = true;
    error = null;
    _signal();
    try {
      final result =
          await repository.write(_id, detail?.origin ?? origin!, body);
      if (!active) return false;
      _clear();
      detail = result;
      _id = result.id;
      return true;
    } catch (e) {
      if (!active) return false;
      final status = e is ApiFailure ? e.status : null;
      final message = e is ApiFailure ? e.message : '暂未收到有效回执';
      if (status != null && status >= 400 && status < 500 && status != 408) {
        _pending = null;
      }
      if (const {401, 403, 404, 409, 410}.contains(status)) _clear();
      error = message;
      if (status == 409) {
        conflict = true;
        if (!creating) {
          busy = false;
          await load();
          if (active && detail != null) error = '$message。已刷新，请核对后重新操作。';
        }
      }
      return false;
    } finally {
      busy = false;
      _signal();
    }
  }

  @override
  void dispose() {
    _closed = true;
    _clear();
    super.dispose();
  }
}
