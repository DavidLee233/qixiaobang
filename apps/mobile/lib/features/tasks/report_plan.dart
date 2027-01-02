import '../../core/api.dart';
import '../../core/resource.dart';

/// 分章请求的本地输入快照。这里只预检契约，权限、预算、持久检查点和
/// 同 request_key 的内容冲突仍由服务端裁决；不在客户端生成或拼接正文。
class ReportPlan {
  final List<String> sections;
  final String? error;
  ReportPlan._(List<String> sections, this.error)
      : sections = List.unmodifiable(sections);

  /// 空白大纲保留旧单次报告；非空时逐行 trim，不静默丢弃中间空章。
  /// CRLF 仅作为换行解析，章名按 Unicode 码点计数，与服务端字符上限一致。
  /// 冻结列表防止确认后或请求在途期间被外部修改顺序。
  factory ReportPlan.parse(String outline) {
    if (outline.trim().isEmpty) return ReportPlan._([], null);
    final sections = outline
        .replaceAll('\r\n', '\n')
        .split('\n')
        .map((line) => line.trim())
        .toList();
    if (sections.length < 2 || sections.length > 16) {
      return ReportPlan._(sections, '分章报告需填写 2–16 章，每行一章。');
    }
    if (sections
        .any((section) => section.isEmpty || section.runes.length > 200)) {
      return ReportPlan._(sections, '每章名称去除首尾空白后需为 1–200 个字符，不可留空行。');
    }
    if (sections
        .any((section) => RegExp(r'[\x00-\x1f\x7f-\x9f]').hasMatch(section))) {
      return ReportPlan._(sections, '章节名称不可包含控制字符。');
    }
    if (sections.toSet().length != sections.length) {
      return ReportPlan._(sections, '章节名称去除首尾空白后不可重复。');
    }
    return ReportPlan._(sections, null);
  }
}

/// 只读服务端完成计数；不从正文长度、任务状态或用量行推测已完成章节。
/// 缺失字段兼容旧单次报告；畸形值提示核对，不能误显示为零或完成。
String? reportProgressLabel(dynamic task) {
  if (task is! Map || task['report_progress'] == null) return null;
  final progress = task['report_progress'];
  if (progress is Map) {
    final completed = progress['completed'], total = progress['total'];
    if (completed is int &&
        total is int &&
        total >= 2 &&
        total <= 16 &&
        completed >= 0 &&
        completed <= total) {
      return '报告章节进度：已完成 $completed / $total 章';
    }
  }
  return '报告章节进度：待核对';
}

/// 新分章响应须同时完成整份任务和全部章节才交付正文；旧报告无进度字段
/// 时仍按 succeeded 判断。字段异常或状态/计数矛盾一律只展示元数据。
bool reportResultAvailable(dynamic task) {
  if (task is! Map || task['status'] != 'succeeded') return false;
  final progress = task['report_progress'];
  if (progress == null) return true;
  return progress is Map &&
      progress['total'] is int &&
      progress['total'] >= 2 &&
      progress['total'] <= 16 &&
      progress['completed'] is int &&
      progress['completed'] == progress['total'];
}

/// 费用仍属于 report 阶段，0 基章号仅在显示时加一；不借用音频段号。
/// null 兼容原单次报告，非法章号不猜测也不参与客户端费用计算。
String? reportSectionLabel(dynamic usage) {
  if (usage is! Map ||
      usage['stage'] != 'report' ||
      usage['report_section_index'] == null) {
    return null;
  }
  final index = usage['report_section_index'];
  return index is int && index >= 0 && index < 16
      ? '报告章节：第 ${index + 1} 章'
      : '报告章节：待核对';
}

/// 任务页面的会话边界，冻结首次打开时的身份、令牌和端点。
/// GET 前后均重验，丢弃换号/换端点后的迟到响应；写入只在原会话显式
/// 调用一次，失败原样交给现有界面处理，绝不在这里重新创建或自动重试。
/// 一旦观察到会话失效，本实例永久关闭，返回原账号也须重开页面。
class TaskSessionRepository extends Repository {
  final Repository delegate;
  final String? _token, _identity;
  final String _endpoint;
  bool _invalidated = false;

  final String expiredMessage;
  TaskSessionRepository(this.delegate,
      {this.expiredMessage = '账号或服务地址已变化，请重新打开任务页面。'})
      : _token = delegate.api.token,
        _identity = delegate.api.recordingIdentity,
        _endpoint = delegate.api.dio.options.baseUrl,
        super(delegate.api);

  bool get active {
    if (_token != api.token ||
        _identity != api.recordingIdentity ||
        _endpoint != api.dio.options.baseUrl) {
      _invalidated = true;
    }
    return !_invalidated;
  }

  void _check() {
    if (!active) throw ApiFailure(expiredMessage);
  }

  @override
  Future<dynamic> get(String path, [Json? query]) async {
    _check();
    final result = await delegate.get(path, query);
    _check();
    return result;
  }

  @override
  Future<dynamic> write(String method, String path, Json body,
      {String? key}) async {
    _check();
    final result = await delegate.write(method, path, body, key: key);
    _check();
    return result;
  }
}
