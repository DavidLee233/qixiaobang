import '../../core/api.dart';
import 'lesson_repository.dart';
import 'record_model.dart';

bool _valid(String value, int max, {bool optional = false}) =>
    (optional || value.trim().isNotEmpty) &&
    value.trim().runes.length <= max &&
    !value.contains('\x00');

class LibraryModel extends RecordModel<LessonBatch> {
  final LessonRepository repository;
  LibraryModel(this.repository);
  String view = 'library', query = '';
  int page = 1;
  Map<String, String> get views => {
        'library': '企业经验',
        'mine': '我提交的',
        if (repository.admin) 'audit': '审核管理'
      };
  @override
  bool get sessionActive => repository.active;
  @override
  Future<LessonBatch> read() => repository.list(view, page, query);

  Future<void> search(String tab, String keyword, {int number = 1}) async {
    if (!check() || !views.containsKey(tab) || number < 1) return;
    if (keyword.trim().runes.length > 100 || keyword.contains('\x00')) {
      warn('搜索关键词最多 100 字，请核对输入');
      return;
    }
    view = tab;
    query = keyword.trim();
    page = number;
    await load();
  }
}

class LessonModel extends RecordModel<Lesson> {
  final LessonRepository repository;
  final String id;
  // 只有从范围内的 library 进入才可登记复用。audit 可跨部门管理，
  // 不能以详情可读推定复用资格；服务器再次核对最新成员归属。
  final bool inLibrary;
  LessonModel(this.repository, this.id, {required this.inLibrary});
  List<String> get operations =>
      data?.operations(inLibrary: inLibrary) ?? const [];
  String? operation;
  @override
  bool get sessionActive => repository.active;
  @override
  Future<Lesson> read() => repository.detail(id);
  @override
  Future<Lesson> post(Json body) => repository.detail(id, body: body);
  @override
  void resetEditor() => operation = null;
  @override
  bool sameRevision(Lesson old, Lesson next) =>
      old.version == next.version &&
      old.reused == next.reused &&
      old.reuseCount == next.reuseCount &&
      old.status == next.status &&
      old.owner == next.owner &&
      old.canAudit == next.canAudit &&
      old.canRevoke == next.canRevoke &&
      (operation == null ||
          next.operations(inLibrary: inLibrary).contains(operation));

  void edit(String? op) {
    if (!check() || (op != null && !operations.contains(op))) return;
    operation = op;
    error = notice = null;
    signal();
  }

  Future<void> apply(String note, {required bool confirmed}) async {
    if (!check() || !confirmed) return;
    final item = data;
    if (item == null || !operations.contains(operation)) {
      warn('经验已过期或权限有变化，请刷新核对');
      return;
    }
    if (!_valid(note, 500)) {
      warn('请填写 1 至 500 字的理由或用途');
      return;
    }
    await send(
        {'version': item.version, 'operation': operation, 'note': note.trim()},
        confirmed: confirmed);
  }
}

class DepartmentModel extends RecordModel<List<Member>> {
  final LessonRepository repository;
  DepartmentModel(this.repository);
  Member? selected;
  @override
  bool get sessionActive => repository.active;
  @override
  Future<List<Member>> read() => repository.departments();
  @override
  Future<List<Member>> post(Json body) => repository.departments(body: body);
  @override
  void resetEditor() => selected = null;
  void edit(Member? member) {
    if (!check() || (member != null && data?.contains(member) != true)) return;
    selected = member;
    notice = error = null;
    signal();
  }

  /// 未分配成员的版本也是服务端事实（初始为 0）。清空后不能自行重置为 0。
  Future<void> assign(String input, {required bool confirmed}) async {
    final row = selected;
    if (!check() || row == null || !confirmed) return;
    if (input != input.trim() ||
        RegExp(r'[\p{C}\p{Zl}\p{Zp}]', unicode: true).hasMatch(input) ||
        !_valid(input, 40, optional: true) ||
        input == row.department) {
      warn('请填写不同的部门名（最多 40 字，无首尾空格），清空可解除分配');
      return;
    }
    await send({'id': row.id, 'department': input, 'version': row.version},
        confirmed: confirmed, keyed: false);
  }
}

typedef ShareState = ({List<String> departments, Lesson? receipt});

class ShareModel extends RecordModel<ShareState> {
  final LessonRepository repository;
  final ShareOrigin origin;
  ShareModel(this.repository, this.origin);
  @override
  bool get finished => data?.receipt != null;
  @override
  bool get sessionActive => repository.active;

  @override
  Future<ShareState> read() async {
    if (!shareValid(origin)) throw ApiFailure('复盘经验已过期，不能申请共享', status: 409);
    final members = await repository.departments();
    final names = members
        .map((m) => m.department)
        .where((name) => name.isNotEmpty)
        .toSet()
        .toList()
      ..sort();
    return (departments: names, receipt: null);
  }

  @override
  bool sameRevision(ShareState old, ShareState next) =>
      old.receipt == null &&
      old.departments.length == next.departments.length &&
      old.departments.every(next.departments.contains);
  @override
  Future<ShareState> post(Json body) async =>
      (departments: const <String>[], receipt: await repository.share(body));

  /// 不提供从个人稿初始化的入口。必须主动选择全企业或当前存在的部门，
  /// 不把空选择当成全企业。有效期与作者由服务端按指定复盘版本取回。
  Future<void> submit(
      {required String title,
      required String lesson,
      required String conditions,
      required String? department,
      required bool confirmed}) async {
    if (!check() || !confirmed || data == null || data!.receipt != null) return;
    if (!shareValid(origin)) {
      warn('复盘经验已过期，不能申请共享');
      return;
    }
    if (department == null ||
        (department.isNotEmpty && !data!.departments.contains(department))) {
      warn('请选择全企业或现有部门');
      return;
    }
    if (!_valid(title, 100) ||
        !_valid(lesson, 1000) ||
        !_valid(conditions, 1000)) {
      warn('请手填共享标题（1 至 100 字）、脱敏经验和适用条件（各 1 至 1000 字）');
      return;
    }
    await send({
      'action_id': origin.actionId,
      'review_version': origin.version,
      'title': title.trim(),
      'lesson': lesson.trim(),
      'conditions': conditions.trim(),
      'department': department
    }, confirmed: confirmed);
  }
}
