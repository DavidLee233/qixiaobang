import '../../core/api.dart';
import '../../core/resource.dart';
import '../actions/action_repository.dart';
import '../tasks/report_plan.dart';
import 'matter_card.dart';

String shortActor(String id) => id.length > 8 ? id.substring(0, 8) : id;

typedef Approver = ({String id, String label, bool self});
typedef SourceChoice = ({MatterSource source, String title, DateTime? updated});
typedef SourceBatch = ({List<SourceChoice> items, bool more});
typedef MatterBatch = ({
  List<MatterSummary> items,
  int total,
  int page,
  int size
});

class MatterSummary {
  final String id, title, status;
  final DateTime updated;
  final int version;
  final bool owner, canDecide;

  MatterSummary(Json row)
      : id = row['id'] as String,
        title = row['title'] as String,
        status = row['status'] as String,
        version = row['version'] as int,
        updated = DateTime.parse(row['updated_at'] as String).toLocal(),
        owner = row['is_owner'] == true,
        canDecide = row['can_decide'] == true && row['status'] == 'pending';
}

class MatterDetail extends MatterSummary {
  final MatterCard card;
  final String? approverId, selected, reason;
  final List<Json> history;
  MatterDetail(super.row)
      : card = MatterCard(row['card'] as Json, row['is_owner'] == true),
        approverId = row['approver_id'] as String?,
        selected = row['selected_option_id'] as String?,
        reason = row['reason'] as String?,
        // 顺序及可见轮次以服务端本次返回为准，禁止拼接上次缓存的其他轮次。
        history = List<Json>.from(row['history'] as List);
  bool get editable =>
      owner && (status == 'draft' || outcomes.containsKey(status));
  bool get submittable => owner && status == 'draft';
  bool get withdrawable => owner && status == 'pending';
}

/// 与打开事项时的登录和服务地址绑定。读写复用已有 Api 解包 data 和
/// error.message，路径相对于已含 /api/v1 的端点。切换会话后拒收迟到结果。
class MatterRepository {
  final Repository _repository;
  final String? _token, _identity;
  final String _endpoint;
  final ActionRepository actions;
  bool _expired = false;
  MatterRepository(this._repository)
      : actions = ActionRepository(_repository),
        _token = _repository.api.token,
        _identity = _repository.api.recordingIdentity,
        _endpoint = _repository.api.dio.options.baseUrl;

  /// 仅用于控制入口，缺少登录编号时由候选接口复核。
  String? get currentUserId => active ? _repository.api.currentUserId : null;

  bool get active {
    final api = _repository.api;
    if (_token == null ||
        _token.isEmpty ||
        api.token != _token ||
        api.recordingIdentity != _identity ||
        api.dio.options.baseUrl != _endpoint) {
      _expired = true;
    }
    return !_expired;
  }

  void _check() {
    if (!active) throw ApiFailure('登录已变化，请重新打开经营事项', status: 401);
  }

  Future<Json> _send(String path,
      {Json? query, String method = 'GET', Json? body}) async {
    _check();
    try {
      final data = body == null
          ? await _repository.get(path, query)
          : await _repository.write(method, path, body);
      return data as Json;
    } finally {
      _check();
    }
  }

  Future<MatterBatch> list(int page, {MatterSource? source}) async {
    final data = await _send('/matters', query: {
      'page': page,
      'page_size': 20,
      if (source != null) ...{
        'source_kind': source.kind,
        'source_id': source.id
      },
    });
    return (
      items: List<Json>.from(data['items']).map(MatterSummary.new).toList(),
      total: data['total'] as int,
      page: data['page'] as int,
      size: data['page_size'] as int
    );
  }

  /// 复用本人任务列表，按工作区版本固定来源。执行版本仅用于排除旧占位
  /// 任务，不能代替版本字段。正文仅判断是否可见，不带回表单、日志或卡片。
  /// 分页按原始总数计算，整页失效或已选时也能继续查下一页。
  Future<SourceBatch> choices(
      String kind, int page, List<MatterSource> existing) async {
    final path = switch (kind) {
      'meeting' => '/meetings',
      'report' => '/reports',
      'intelligence' => '/intelligence/tasks',
      _ => throw ApiFailure('请从对话选择本人发送的消息'),
    };
    final data = await _send(path,
        query: {'status': 'succeeded', 'page': page, 'page_size': 20});
    final items = <SourceChoice>[];
    final seen = {for (final ref in existing) (ref.kind, ref.id)};
    for (final row in rows(data)) {
      final choice = _choice(row, kind);
      if (choice != null && seen.add((kind, choice.source.id))) {
        items.add(choice);
      }
    }
    return (items: items, more: page * 20 < (data['total'] as int));
  }

  SourceChoice? _choice(Json row, String kind) {
    final id = row['id'], title = row['title'], version = row['version'];
    final execution = row['execution_version'], result = row['result'];
    if (row['status'] != 'succeeded' ||
        row['available'] == false ||
        (row['kind'] ?? kind) != kind ||
        id is! String ||
        !RegExp(r'^[A-Za-z0-9_-]{1,36}$').hasMatch(id) ||
        title is! String ||
        title.trim().isEmpty ||
        version is! int ||
        version < 1 ||
        execution is! int ||
        execution < 1 ||
        result is! Map ||
        result.isEmpty ||
        (kind == 'report' && !reportResultAvailable(row))) {
      return null;
    }
    return (
      source: (kind: kind, id: id, version: version),
      title: title,
      updated: DateTime.tryParse(row['updated_at'] ?? '')
    );
  }

  /// 重开事项时契约只给引用。作者主动核对标题才读本人任务，不遍历
  /// 全部列表，也不拿已改版的任务标题冒充历史版本。消息没有此入口。
  Future<String> sourceTitle(MatterSource source) async {
    if (!const {'meeting', 'report', 'intelligence'}.contains(source.kind) ||
        !RegExp(r'^[A-Za-z0-9_-]{1,36}$').hasMatch(source.id)) {
      throw ApiFailure('无法核对该来源');
    }
    final row = await _send('/tasks/${source.id}');
    final choice = _choice(row, source.kind);
    if (choice == null || choice.source != source) {
      throw ApiFailure('原版本已变化或不可用');
    }
    return choice.title;
  }

  Future<List<Approver>> approvers() async {
    final data = await _send('/matters/approvers');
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
    if (id.isEmpty || id == '.' || id == '..') throw ApiFailure('事项编号无效');
    return '/matters/${Uri.encodeComponent(id)}';
  }

  Future<MatterDetail> read(String id, {int? version}) async {
    final path = _path(id);
    final data =
        await _send(version == null ? path : '$path/versions/$version');
    final detail = MatterDetail(data);
    if (detail.id != id || (version != null && detail.version != version)) {
      throw ApiFailure('返回的事项或版本不匹配，请重新读取');
    }
    return detail;
  }

  /// 只读取该批准版本的完整行动集合。提交时以正文携带版本和服务端
  /// 指纹，不用查询参数重写目标版本，也不在客户端计算或更新指纹。
  Future<Json> summary(ActionOrigin origin, {Json? body}) async {
    final path = '${_path(origin.id)}/summary';
    final row = await (body == null
        ? _send(path, query: {'matter_version': origin.version})
        : _send(path, method: 'POST', body: body));
    if (row['matter_id'] != origin.id ||
        row['matter_version'] != origin.version) {
      throw ApiFailure('综合复盘与批准版本不匹配，请返回事项核对', status: 404);
    }
    return row;
  }

  /// 写操作的版本和幂等键均放在正文，不依赖 HTTP 重放。只有服务端完整
  /// 返回目标事项的新版本才替换当前页面，绝不在本地推算最新审批状态。
  Future<MatterDetail> change(
      MatterDetail? current, String action, Json body) async {
    final path = current == null ? '/matters' : _path(current.id);
    final save = action == 'save';
    final result = MatterDetail(await _send(save ? path : '$path/$action',
        method: save && current != null ? 'PUT' : 'POST', body: body));
    if (current != null &&
        (result.id != current.id || result.version <= current.version)) {
      throw ApiFailure('未收到事项新版本，请刷新核对');
    }
    return result;
  }
}
