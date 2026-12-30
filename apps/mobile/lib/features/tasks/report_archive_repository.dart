import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../../core/private_identity_scope.dart';
import 'report_delivery_repository.dart';

/// 历史列表只接收元数据。失效记录必须没有标题或正文，不能显示旧缓存。
class ReportArchiveItem {
  final int version;
  final String digest, title, generatedAt, archivedAt;
  final bool available;
  const ReportArchiveItem._(this.version, this.digest, this.title,
      this.generatedAt, this.archivedAt, this.available);

  factory ReportArchiveItem.parse(dynamic value) {
    if (!_keys(value, {
          'version',
          'digest',
          'title',
          'generated_at',
          'archived_at',
          'available'
        }) ||
        value['version'] is! int ||
        value['version'] < 1 ||
        value['available'] is! bool ||
        (value['available']
            ? (!_digest(value['digest']) ||
                value['title'] is! String ||
                (value['title'] as String).trim().isEmpty ||
                value['title'].length > 300 ||
                !_time(value['generated_at']))
            : (value['digest'] != '' ||
                value['title'] != '' ||
                value['generated_at'] != '')) ||
        !_time(value['archived_at'])) {
      throw const FormatException('Invalid report archive item');
    }
    return ReportArchiveItem._(
        value['version'] as int,
        value['digest'] as String,
        value['title'] as String,
        value['generated_at'] as String,
        value['archived_at'] as String,
        value['available'] as bool);
  }
}

class ReportArchiveListing {
  final List<ReportArchiveItem> items;
  final int page, pageSize, total;
  ReportArchiveListing._(
      List<ReportArchiveItem> items, this.page, this.pageSize, this.total)
      : items = List.unmodifiable(items);

  factory ReportArchiveListing.parse(Json value, int page, int pageSize) {
    if (!_keys(value, {'items', 'page', 'page_size', 'total'}) ||
        value['page'] is! int ||
        value['page'] != page ||
        value['page_size'] is! int ||
        value['page_size'] != pageSize ||
        value['total'] is! int ||
        value['total'] < 0 ||
        value['items'] is! List ||
        (value['items'] as List).length > pageSize) {
      throw const FormatException('Invalid report archive page');
    }
    final items =
        (value['items'] as List).map(ReportArchiveItem.parse).toList();
    if (items.map((item) => item.version).toSet().length != items.length ||
        items.length > value['total'] ||
        (items.isNotEmpty &&
            (page - 1) * pageSize + items.length > value['total'])) {
      throw const FormatException('Invalid report archive pagination');
    }
    return ReportArchiveListing._(items, page, pageSize, value['total'] as int);
  }
}

/// 本人报告归档端口：只提交所见宿主行版本/摘要/确认，不上传正文。
/// 服务端负责真实完成、原来源及授权复核和同版本同内容幂等；客户端不
/// 自动重放写入。冻结身份、令牌、端点，在途取消/迟到结果均不得跨账号。
class ReportArchiveRepository {
  final Api api;
  final String reportId;
  final int? currentVersion;
  final String? _token, _scope;
  final String _endpoint;
  final _pending = <CancelToken>{};
  bool _invalid = false;
  int _generation = 0;

  ReportArchiveRepository(this.api, this.reportId, {this.currentVersion})
      : _token = api.token,
        _scope = privateIdentityScope(api),
        _endpoint = api.dio.options.baseUrl;

  bool get active {
    if (_token == null ||
        _token.isEmpty ||
        _scope == null ||
        !RegExp(r'^[A-Za-z0-9-]{1,100}$').hasMatch(reportId) ||
        (currentVersion != null && currentVersion! < 1) ||
        api.token != _token ||
        privateIdentityScope(api) != _scope ||
        api.dio.options.baseUrl != _endpoint) {
      close();
    }
    return !_invalid;
  }

  ReportDeliveryRepository delivery(int version, {bool archived = false}) {
    if (!active || version < 1) {
      throw ApiFailure('会话已变化，请返回报告详情重新打开。');
    }
    return ReportDeliveryRepository(api, reportId, version, archived: archived);
  }

  Future<Json> _request(String method, {Json? body, Json? query}) async {
    if (!active) throw ApiFailure('会话已变化，请返回报告详情重新打开。');
    final generation = _generation;
    final cancel = CancelToken();
    _pending.add(cancel);
    try {
      final response = await api.dio.request<dynamic>(
          '$_endpoint/reports/$reportId/versions',
          data: body,
          queryParameters: query,
          cancelToken: cancel,
          options: Options(
              method: method,
              headers: {'Authorization': 'Bearer $_token'},
              responseType: ResponseType.json,
              followRedirects: false,
              maxRedirects: 0));
      if (!active || generation != _generation || cancel.isCancelled) {
        throw ApiFailure('归档请求已失效，请刷新历史核对。');
      }
      final envelope = response.data;
      // 创建（含幂等命中）必须201，分页读取必须200；不能把意外的
      // 其它2xx当作有效归档回执，否则会误报成功并跳过历史核对。
      if (response.statusCode != (method == 'POST' ? 201 : 200) ||
          envelope is! Map ||
          envelope['data'] is! Map) {
        throw const FormatException('Invalid report archive envelope');
      }
      return Map<String, dynamic>.from(envelope['data'] as Map);
    } on DioException catch (failure) {
      // 不回显服务器正文、凭据或全局退出；旧请求401不能清除新账号。
      final payload = failure.response?.data;
      final error = payload is Map ? payload['error'] : null;
      final code = error is Map ? error['code'] : null;
      throw ApiFailure('报告归档请求未完成。',
          status: failure.response?.statusCode,
          code: code is String && RegExp(r'^[A-Za-z0-9_]{1,64}$').hasMatch(code)
              ? code
              : null);
    } finally {
      _pending.remove(cancel);
    }
  }

  Future<ReportArchiveListing> list({int page = 1, int pageSize = 20}) async {
    if (page < 1 || pageSize < 1 || pageSize > 100) {
      throw const FormatException('Invalid archive page selection');
    }
    return ReportArchiveListing.parse(
        await _request('GET', query: {'page': page, 'page_size': pageSize}),
        page,
        pageSize);
  }

  /// 只接受当前预览的摘要。回执仍使用原交付白名单且逐字段核对内容，
  /// 畸形/丢失回执视为结果未知，Model要求本人刷新历史，不再次提交。
  Future<ReportDeliveryPreview> archive(ReportDeliveryPreview seen,
      {required bool confirmed}) async {
    if (!confirmed ||
        currentVersion == null ||
        seen.version != currentVersion) {
      throw const FormatException('Invalid archive confirmation');
    }
    final receipt = ReportDeliveryRepository.parsePreview(
        await _request('POST', body: {
          'version': currentVersion,
          'digest': seen.digest,
          'confirmed': true,
        }),
        currentVersion!);
    if (receipt.digest != seen.digest ||
        !_same(receipt.document, seen.document)) {
      throw const FormatException('Invalid archive receipt');
    }
    return receipt;
  }

  void cancelPending() {
    _generation++;
    for (final cancel in _pending.toList()) {
      cancel.cancel('Report archive cleared');
    }
    _pending.clear();
  }

  void close() {
    _invalid = true;
    cancelPending();
  }
}

bool _keys(dynamic value, Set<String> keys) =>
    value is Map &&
    value.length == keys.length &&
    keys.every(value.containsKey);
bool _digest(dynamic value) =>
    value is String && RegExp(r'^[a-f0-9]{64}$').hasMatch(value);
bool _time(dynamic value) =>
    value is String && value.length <= 100 && DateTime.tryParse(value) != null;
bool _same(dynamic left, dynamic right) {
  if (left is Map && right is Map) {
    return left.length == right.length &&
        left.keys.every(
            (key) => right.containsKey(key) && _same(left[key], right[key]));
  }
  if (left is List && right is List) {
    return left.length == right.length &&
        List.generate(left.length, (i) => i)
            .every((i) => _same(left[i], right[i]));
  }
  return left == right;
}
