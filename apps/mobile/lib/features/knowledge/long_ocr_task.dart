import 'document_import_preview.dart';

// 与发布侧的规范域名一致。这里不做大小写、空白或 URI 归一化，防止授权界面
// 展示的目的地与任务实际绑定的主机不同。手机只向原业务 API 提交确认。
final _host = RegExp(
    r'^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$');

String _checkedHost(dynamic value) {
  if (value is! String ||
      value.length > 253 ||
      !_host.hasMatch(value) ||
      value == 'home.arpa' ||
      const ['.local', '.internal', '.localhost', '.home.arpa']
          .any(value.endsWith)) {
    throw const FormatException('Invalid OCR host');
  }
  return value;
}

/// 仅本次按文件查询得到的选项可用于新建。令牌不展示、不持久化，
/// 也不能用同一域名的新令牌替代用户在确认框中看到的那一次选项。
class ExternalOcrOffer {
  final String host;
  final String _token;
  const ExternalOcrOffer._(this.host, this._token);

  static ExternalOcrOffer? parse(dynamic raw) {
    if (raw == null) return null;
    if (raw is! Map || raw.length != 2) {
      throw const FormatException('Invalid OCR offer');
    }
    final token = raw['token'];
    if (token is! String ||
        token.length != 64 ||
        !RegExp(r'^[0-9a-f]{64}$').hasMatch(token)) {
      throw const FormatException('Invalid OCR offer');
    }
    return ExternalOcrOffer._(_checkedHost(raw['host']), token);
  }

  Map<String, dynamic> get startFields => {
        'route': 'external',
        'external_authorized': true,
        'offer_token': _token,
      };
}

/// 一次性校验整个响应。进度页不保留正文，核对页不使用新建选项推断原任务去向。
typedef LongOcrReceipt = ({
  LongOcrTask? task,
  ExternalOcrOffer? offer,
  DocumentImportPreview? preview,
});

/// 状态页只保留任务元数据。核对页另行按文件和任务号验证完整正文。
class LongOcrTask {
  final String id, status;
  final String? reason, externalHost;
  bool get external => externalHost != null;
  final int done, total, attempt;
  final bool resumable;
  final DateTime expires;
  const LongOcrTask._(this.id, this.status, this.reason, this.done, this.total,
      this.attempt, this.resumable, this.expires, this.externalHost);

  static const statuses = {
    'queued': '等待识别',
    'running': '正在识别',
    'ready': '识别完成',
    'expired': '草稿已过期',
    'cancelled': '草稿已清除',
    'failed': '识别未完成',
  };
  static const recoverable = {
    'ocr_timeout',
    'ocr_busy',
    'ocr_runtime_unavailable',
    'ocr_interrupted',
    'ocr_budget_exhausted',
    'ocr_service_unavailable',
  };
  static const _externalReasons = {
    'ocr_budget_exhausted',
    'ocr_service_unavailable',
    'ocr_route_changed'
  };
  static const _jobFields = {
    'job_id',
    'file_id',
    'route',
    'external_host',
    'status',
    'reason',
    'completed_pages',
    'total_pages',
    'attempt',
    'expires_at',
    'can_resume',
    'preview',
  };

  // 服务端按 UTC 返回草稿截止时间。Dart 默认会把 2 月 31 日等越界值滚入
  // 下个月，不能据此向用户展示更晚的可确认时间。
  static final _utcTime = RegExp(
      r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$');
  bool get finished => status == 'expired' || status == 'cancelled';
  bool get restart => finished || status == 'failed' && !resumable;

  static LongOcrTask? parse(dynamic data, String fileId) =>
      parseReceipt(data, fileId).task;

  static LongOcrReceipt parseReceipt(dynamic data, String fileId) {
    const invalid = FormatException('Invalid OCR task');
    if (data is! Map ||
        !data.containsKey('job') ||
        data.keys.any((key) => key != 'job' && key != 'external_offer') ||
        !documentUuid.hasMatch(fileId)) {
      throw invalid;
    }
    final offer = ExternalOcrOffer.parse(data['external_offer']);
    final job = data['job'];
    if (job == null) return (task: null, offer: offer, preview: null);
    if (job is! Map ||
        job['file_id'] != fileId ||
        !job.keys.every(_jobFields.contains)) {
      throw invalid;
    }
    // 只兼容旧回执缺省路由。显式 null、未知路由、外部无主机或本地带主机均拒绝。
    final route = job.containsKey('route') ? job['route'] : 'local';
    if (job.containsKey('route') && !job.containsKey('external_host')) {
      throw invalid;
    }
    final host = switch (route) {
      'local' when job['external_host'] == null => null,
      'external' => _checkedHost(job['external_host']),
      _ => throw invalid,
    };
    final id = job['job_id'], status = job['status'], reason = job['reason'];
    final done = job['completed_pages'],
        total = job['total_pages'],
        attempt = job['attempt'];
    final rawExpires = job['expires_at'];
    if (rawExpires is! String || !_utcTime.hasMatch(rawExpires)) throw invalid;
    final expires = DateTime.tryParse(rawExpires);
    if (id is! String ||
        id.length != 36 ||
        !documentUuid.hasMatch(id) ||
        status is! String ||
        !statuses.containsKey(status) ||
        expires == null ||
        !expires.toIso8601String().startsWith(rawExpires.substring(0, 19)) ||
        !job.containsKey('preview') ||
        !job.containsKey('reason') ||
        reason != null && reason is! String ||
        host == null && _externalReasons.contains(reason) ||
        attempt is! int ||
        attempt < 1 ||
        attempt > 3 ||
        total is! int ||
        done is! int ||
        done < 0 ||
        total < done ||
        total > 32 ||
        (status == 'ready'
            ? (total == 0 || done != total || job['preview'] is! Map)
            : (job['preview'] != null || total > 0 && done == total))) {
      throw invalid;
    }
    final validReason = switch (status) {
      'failed' => recoverable.contains(reason) ||
          const {
            'ocr_route_changed',
            'ocr_invalid',
            'ocr_limit_exceeded',
            'ocr_no_text',
            'ocr_low_confidence',
            'ocr_source_changed',
            'ocr_access_revoked',
          }.contains(reason),
      'cancelled' => const {
          null,
          'ocr_cancelled',
          'ocr_access_revoked',
          'ocr_source_changed'
        }.contains(reason),
      'expired' => reason == 'ocr_expired' || reason == null,
      _ => reason == null,
    };
    final resumable =
        status == 'failed' && attempt < 3 && recoverable.contains(reason);
    if (!validReason || job['can_resume'] != resumable) throw invalid;
    final preview = status == 'ready'
        ? DocumentImportPreview.parse(job['preview'], fileId,
            ocr: true, longPages: total, external: host != null)
        : null;
    final task = LongOcrTask._(id, status, reason as String?, done, total,
        attempt, resumable, expires, host);
    return (task: task, offer: offer, preview: preview);
  }
}
