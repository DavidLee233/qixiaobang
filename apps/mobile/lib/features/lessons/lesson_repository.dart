import '../../core/api.dart';
import '../../core/resource.dart';
import '../actions/action_model.dart' show beijingToday, validDue;
import '../tasks/report_plan.dart';

const lessonStates = {
  'pending': '待审核',
  'published': '已发布',
  'rejected': '已驳回',
  'revoked': '已撤销',
  'expired': '已过期'
};
const lessonOps = {
  'approve': '审核通过',
  'reject': '驳回',
  'revoke': '撤销共享',
  'reuse': '登记复用'
};

class Lesson {
  final String id,
      title,
      lesson,
      conditions,
      department,
      validUntil,
      status,
      note;
  final int version, reuseCount;
  final bool owner, canAudit, canRevoke, reused;
  Lesson(Json row)
      : id = row['id'],
        title = row['title'],
        lesson = row['lesson'],
        conditions = row['conditions'],
        department = row['department'],
        validUntil = row['valid_until'],
        status = row['status'],
        version = row['version'],
        owner = row['is_owner'],
        canAudit = row['can_audit'],
        canRevoke = row['can_revoke'],
        note = row['note'],
        reuseCount = row['reuse_count'],
        reused = row['reused'];
  String get scope => department.isEmpty ? '全企业' : '部门 · $department';
  bool get expired =>
      status == 'expired' || !validDue(validUntil, beijingToday());
  String get state => expired && (status == 'pending' || status == 'published')
      ? '已过期'
      : lessonStates[status] ?? '未知状态';

  /// 只使用当前读回的权限投影。作者不能自审，不能从管理员身份推断可撤销。
  /// 复用只登记一次；部门内可见性和并发重复由服务端在写入时再次核验。
  List<String> operations({required bool inLibrary}) => [
        if (!expired && status == 'pending' && canAudit && !owner) ...[
          'approve',
          'reject'
        ],
        if (inLibrary && !expired && status == 'published' && !reused) 'reuse',
        if (canRevoke &&
            (status == 'pending' || status == 'published') &&
            !expired)
          'revoke',
      ];
}

typedef LessonBatch = ({List<Lesson> items, int page, int size, int total});
typedef Member = ({String id, String department, int version});
typedef ShareOrigin = ({String actionId, int version, String until});

/// 和入口共享冻结的登录范围。经验页只接收脱敏共享版以及必要的复盘定位，
/// 不读取个人记忆、原始行动或经营指标。部门名单只用于管理员管理和范围选择。
class LessonRepository {
  final TaskSessionRepository _session;
  final bool admin;
  LessonRepository(Repository repository, {required this.admin})
      : _session = repository is TaskSessionRepository
            ? repository
            : TaskSessionRepository(repository);
  bool get active =>
      _session.active && (_session.api.token?.isNotEmpty ?? false);
  String? get userId => active ? _session.api.currentUserId : null;

  void _check({bool management = false}) {
    if (!active) throw ApiFailure('登录已变化', status: 401);
    if (management && !admin) throw ApiFailure('需要企业管理员权限', status: 403);
  }

  Future<LessonBatch> list(String view, int page, String q) async {
    _check(management: view == 'audit');
    final row = await _session.get('/lessons', {
      'view': view,
      'page': page,
      'page_size': 20,
      if (q.isNotEmpty) 'q': q
    });
    return (
      items: List<Json>.from(row['items']).map(Lesson.new).toList(),
      page: row['page'] as int,
      size: row['page_size'] as int,
      total: row['total'] as int
    );
  }

  Future<Lesson> detail(String id, {Json? body}) async {
    _check();
    if (id.isEmpty || id == '.' || id == '..' || id == 'departments') {
      throw ApiFailure('经验编号无效');
    }
    final path = '/lessons/${Uri.encodeComponent(id)}';
    final result = Lesson(body == null
        ? await _session.get(path)
        : await _session.write('POST', path, body));
    if (result.id != id) throw ApiFailure('经验回执不匹配', status: 404);
    return result;
  }

  Future<Lesson> share(Json body) async {
    _check(management: true);
    return Lesson(await _session.write('POST', '/lessons', body));
  }

  Future<List<Member>> departments({Json? body}) async {
    _check(management: true);
    const path = '/lessons/departments';
    final row = body == null
        ? await _session.get(path)
        : await _session.write('POST', path, body);
    return [
      for (final item in row['items'] as List)
        (
          id: item['id'] as String,
          department: item['department'] as String,
          version: item['version'] as int
        )
    ];
  }
}

bool shareValid(ShareOrigin origin) =>
    origin.version > 0 &&
    origin.actionId.isNotEmpty &&
    validDue(origin.until, beijingToday());
