import 'dart:typed_data';

import '../../core/api.dart';
import '../../core/private_download.dart';
import '../../core/resource.dart';
import '../tasks/report_plan.dart';
import '../lessons/lesson_repository.dart';
import 'action_evidence.dart';
import 'review_data.dart';

/// 与企业成员列表的编号口径一致。短测试编号无需截断，正式编号只显示
/// 前八位及末四位。显示值不作为候选人的提交编号，也不写入本地存储。
String memberNumber(String id) => id.length < 13
    ? id
    : '${id.substring(0, 8)}·${id.substring(id.length - 4)}';

const actionStates = {
  'todo': '待开始',
  'in_progress': '进行中',
  'blocked': '已阻塞',
  'pending_review': '待验收',
  'completed': '已完成',
  'cancelled': '已取消',
};

const actionOperations = {
  'create': '派发行动',
  'start': '开始执行',
  'progress': '更新进度',
  'block': '标记阻塞',
  'resume': '恢复执行',
  'submit': '提交验收',
  'accept': '验收通过',
  'return': '退回修改',
  'reassign': '转派行动',
  'extend': '延期',
  'cancel': '取消行动',
};

/// 新建页面只保留已批准的事项定位。派发正文由批准人另行填写，不能把
/// 决策卡、原始引用、审批理由或成员登录资料自动带给执行人。
typedef ActionOrigin = ({String id, int version});
typedef Assignee = ({String id, String label, bool self});
typedef ActionBatch = ({
  List<ActionSummary> items,
  int page,
  int size,
  int total
});

class ActionSummary {
  final String id,
      title,
      status,
      assigneeId,
      assigneeLabel,
      dispatcherId,
      dueDate;
  final int version, progress, overdueDays;
  final ActionOrigin origin;
  final bool overdue, dispatcher, assignee, assigneeActive;
  final DateTime updated;

  ActionSummary(Json row)
      : id = row['id'] as String,
        title = row['title'] as String,
        origin = (
          id: row['matter_id'] as String,
          version: row['matter_version'] as int
        ),
        assigneeId = row['assignee_id'] as String,
        assigneeLabel = row['assignee_label'] as String,
        dispatcherId = row['dispatcher_id'] as String,
        dueDate = row['due_date'] as String,
        progress = row['progress'] as int,
        status = row['status'] as String,
        version = row['version'] as int,
        overdue = row['overdue'] == true,
        // 老数据只有逾期标志，不凭设备日期猜天数，也不把缺失的在职标志当离职。
        overdueDays = row['overdue_days'] as int? ?? 0,
        assigneeActive = row['assignee_active'] != false,
        dispatcher = row['is_dispatcher'] == true,
        assignee = row['is_assignee'] == true,
        updated = DateTime.parse(row['updated_at'] as String) {
    if (!dispatcher && !assignee) throw ApiFailure('当前账号无权查看此行动', status: 403);
  }

  /// 两种身份可同时成立。可用操作只取本次服务端投影，不从派发人编号
  /// 推测管理员资格，也不因原决策被修订而阻塞独立行动的执行。
  List<String> get operations {
    if (!const {'todo', 'in_progress', 'blocked', 'pending_review'}
        .contains(status)) {
      return const [];
    }
    return [
      if (assignee && assigneeActive) ...[
        if (status == 'todo') 'start',
        if (status == 'in_progress') ...['progress', 'submit'],
        if (status == 'todo' || status == 'in_progress') 'block',
        if (status == 'blocked') 'resume',
      ],
      if (dispatcher) ...[
        if (status == 'pending_review') ...['accept', 'return'],
        'extend',
        'reassign',
        'cancel',
      ],
    ];
  }
}

class ActionDetail extends ActionSummary {
  // 负责人验收后仍能查看行动，但只有仍有派发权限的管理员能进入复盘。
  // 这里仅控制入口；原批准是否有效、是否仍在职由复盘接口逐次核验。
  bool get canReview => status == 'completed' && dispatcher;

  final String criteria;
  final String? evidence;
  final List<Json> history;
  // 新负责人可以读文字记录，但不能继承前任的附件。旧版历史无附件字段。
  EvidenceAttachment? attachment(Json row) {
    if (!dispatcher && !(assignee && row['actor_id'] == assigneeId)) {
      return null;
    }
    if (row
        case {
          'operation': 'submit',
          'version': int version,
          'attachment': {
            'name': String name,
            'size_bytes': int size,
            'sha256': String digest
          },
        }) {
      return (version: version, name: name, size: size, digest: digest);
    }
    return null;
  }

  ActionDetail(super.row)
      : criteria = row['criteria'] as String,
        evidence = row['evidence'] as String?,
        history = List<Json>.from(row['history'] as List);
}

/// 复用任务仓储的身份、令牌、端点冻结和 Api 的 data / error.message 解包。
/// 行动读取与事项读取分开授权，列表、详情和事件回执均只访问 /actions。
class ActionRepository {
  final TaskSessionRepository _session;
  ActionRepository(Repository repository)
      : _session = TaskSessionRepository(repository);
  // 只有服务器已授权的复盘才开放共享页，继续使用原会话，避免跨账号提交。
  LessonRepository get lessons => LessonRepository(_session, admin: true);
  bool get active =>
      _session.active && (_session.api.token?.isNotEmpty ?? false);

  String? get myNumber {
    final id = active ? _session.api.currentUserId : null;
    return id == null ? null : memberNumber(id);
  }

  void _check() {
    if (!active) throw ApiFailure('登录已变化，请重新打开行动中心', status: 401);
  }

  Future<ActionBatch> list(int page,
      {String? status, String? matterId, String? deadline}) async {
    _check();
    final data = await _session.get('/actions', {
      'page': page,
      'page_size': 20,
      if (status != null) 'status': status,
      // 北京日界、终态排除和跨页排序统一交给服务端，不能在当前页截取。
      if (deadline != null) 'deadline': deadline,
      if (matterId != null) 'matter_id': matterId,
    });
    return (
      items: List<Json>.from(data['items']).map(ActionSummary.new).toList(),
      page: data['page'] as int,
      size: data['page_size'] as int,
      total: data['total'] as int
    );
  }

  Future<List<Assignee>> assignees(ActionOrigin origin) async {
    _check();
    final data = await _session.get('/actions/assignees', {
      'matter_id': origin.id,
      'matter_version': origin.version,
    });
    return _members(data);
  }

  /// 转派只校验这项行动的派发权限；原事项修订后仍允许更换负责人。
  Future<List<Assignee>> replacements(ActionDetail item) async {
    _check();
    final data = await _session.get('${_path(item.id)}/assignees');
    return _members(data).where((p) => p.id != item.assigneeId).toList();
  }

  List<Assignee> _members(Json data) {
    return [
      for (final row in data['items'] as List)
        (
          id: row['id'] as String,
          label: row['label'] as String,
          self: row['is_self'] == true
        )
    ];
  }

  String _path(String id) {
    if (id.isEmpty || id == '.' || id == '..') throw ApiFailure('行动编号无效');
    return '/actions/${Uri.encodeComponent(id)}';
  }

  Future<ActionDetail> read(String id) async {
    _check();
    final action = ActionDetail(await _session.get(_path(id)));
    if (action.id != id) throw ApiFailure('返回的行动编号不匹配');
    return action;
  }

  ResourceModel fileList() => ResourceModel(_session, '/files');

  String _evidencePath(String id, EvidenceAttachment attachment) =>
      '${_path(id)}/evidence/${attachment.version}';

  PrivateDownload evidenceDownload(String id, EvidenceAttachment attachment) =>
      PrivateDownload(_session.api, _evidencePath(id, attachment),
          attachment.name, attachment.size);

  Future<Uint8List> download(String id, EvidenceAttachment attachment) {
    _check();
    return readEvidence(
        _session, _evidencePath(id, attachment), attachment.size);
  }

  /// 复盘与已验收行动一一对应。从记忆反查时也只请求受授权的上下文，
  /// 不拼接原事项或凭证，不以本地记忆推断当前仍有复盘读取权限。
  Future<ReviewContext> review(String id, {ReviewWrite? write}) async {
    _check();
    final path = '${_path(id)}/review';
    final data = write == null
        ? await _session.get(path)
        : await _session.write(
            'POST', '$path${write.operation.suffix}', write.body);
    _check();
    return ReviewContext(data, id);
  }

  /// 请求键只在正文中传递。未知结果交给页面原键重试，禁止自行重放。
  /// 事件必须仍属于原行动与原决定，不能把其他版本的回执当作执行成功。
  Future<ActionDetail> write(String? id, ActionOrigin origin, Json body) async {
    _check();
    final path = id == null ? '/actions' : '${_path(id)}/events';
    final result = ActionDetail(await _session.write('POST', path, body));
    if (result.origin != origin ||
        (id != null &&
            (result.id != id || result.version <= (body['version'] as int)))) {
      throw ApiFailure('行动回执与请求不匹配，请核对最新状态');
    }
    return result;
  }
}
