import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../../core/private_identity_scope.dart';

enum ReportExportFormat {
  pdf('application/pdf', 4 * 1024 * 1024),
  txt('text/plain', 270 * 1024);

  final String mimeType;
  final int maxBytes;
  const ReportExportFormat(this.mimeType, this.maxBytes);
}

/// 不可变白名单快照；确认期间任何外部响应引用都不能替换已展示的正文。
class ReportDeliveryPreview {
  final int version;
  final String digest;
  final Json document;
  const ReportDeliveryPreview._(this.version, this.digest, this.document);
}

/// 页面仅持有打开详情时选定的行版本，不查询并偷偷换成最新报告。
/// 会话、本人或端点变化后永久失效；取消在途请求，不自动重试或跟随重定向。
class ReportDeliveryRepository {
  final Api api;
  final String reportId;
  final int version;
  final bool archived;
  final String? _token, _scope;
  final String _endpoint;
  final _pending = <CancelToken>{};
  bool _invalid = false;
  int _generation = 0;

  ReportDeliveryRepository(this.api, this.reportId, this.version,
      {this.archived = false})
      : _token = api.token,
        _scope = privateIdentityScope(api),
        _endpoint = api.dio.options.baseUrl;

  bool get active {
    if (_token == null ||
        _token.isEmpty ||
        _scope == null ||
        version < 1 ||
        !RegExp(r'^[A-Za-z0-9-]{1,100}$').hasMatch(reportId) ||
        api.token != _token ||
        privateIdentityScope(api) != _scope ||
        api.dio.options.baseUrl != _endpoint) {
      close();
    }
    return !_invalid;
  }

  Future<Response<dynamic>> _request(String method, String path,
      {Json? body, Json? query, ReportExportFormat? format}) async {
    if (!active) throw ApiFailure('会话已变化，请返回报告详情重新打开。');
    final generation = _generation;
    final cancel = CancelToken();
    _pending.add(cancel);
    try {
      final response = await api.dio.request<dynamic>('$_endpoint$path',
          data: body,
          queryParameters: query,
          cancelToken: cancel,
          onReceiveProgress: format == null
              ? null
              : (received, total) {
                  if (received > format.maxBytes || total > format.maxBytes) {
                    cancel.cancel('Report delivery limit');
                  }
                },
          options: Options(
              method: method,
              headers: {'Authorization': 'Bearer $_token'},
              responseType:
                  format == null ? ResponseType.json : ResponseType.bytes,
              followRedirects: false,
              maxRedirects: 0));
      if (!active) throw ApiFailure('会话已变化，请返回报告详情重新打开。');
      if (generation != _generation || cancel.isCancelled) {
        throw ApiFailure('报告交付请求已取消，请重新预览所选版本。');
      }
      if (response.isRedirect ||
          response.statusCode != (path.endsWith('/shares') ? 201 : 200)) {
        throw const FormatException('Invalid report delivery status');
      }
      return response;
    } on DioException catch (failure) {
      // 不回显服务端正文或触发全局退出；迟到的旧会话401不能退出新账号。
      dynamic payload = failure.response?.data;
      if (payload is List<int> && payload.length < 8192) {
        try {
          payload = jsonDecode(utf8.decode(payload));
        } catch (_) {
          payload = null;
        }
      }
      final error = payload is Map ? payload['error'] : null;
      final code = error is Map ? error['code'] : null;
      final request = payload is Map ? payload['request_id'] : null;
      throw ApiFailure('报告交付请求未完成。',
          status: failure.response?.statusCode,
          code: code is String && RegExp(r'^[A-Za-z0-9_]{1,64}$').hasMatch(code)
              ? code
              : null,
          requestId: request is String &&
                  RegExp(r'^[A-Za-z0-9._:-]{1,100}$').hasMatch(request)
              ? request
              : null);
    } finally {
      _pending.remove(cancel);
    }
  }

  Json _data(Response<dynamic> response) {
    final value = response.data;
    if (value is! Map || value['data'] is! Map) {
      throw const FormatException('Invalid report envelope');
    }
    return Map<String, dynamic>.from(value['data'] as Map);
  }

  Future<ReportDeliveryPreview> preview() async {
    final value = _data(await _request(
        'POST', '/reports/$reportId/delivery-preview',
        body: {'version': version, if (archived) 'archived': true}));
    return parsePreview(value, version);
  }

  /// 归档回执和交付预览共用同一白名单，绝不放宽历史正文的校验。
  static ReportDeliveryPreview parsePreview(Json value, int version) {
    final document = value['document'];
    if (value['version'] != version ||
        value['version'] is! int ||
        value['digest'] is! String ||
        !RegExp(r'^[a-f0-9]{64}$').hasMatch(value['digest']) ||
        !_keys(value, {'version', 'digest', 'document'}) ||
        !_keys(document, {
          'title',
          'report_version',
          'generated_at',
          'sections',
          'sources'
        }) ||
        !_text(document['title'], 300) ||
        document['report_version'] is! int ||
        document['report_version'] != version ||
        !_time(document['generated_at']) ||
        document['sections'] is! List ||
        document['sources'] is! List ||
        utf8.encode(jsonEncode(value)).length > 270 * 1024) {
      throw const FormatException('Invalid report preview');
    }
    final sources = document['sources'] as List,
        sections = document['sections'] as List;
    final sourceIds = <String>{};
    if (sources.isEmpty ||
        sources.length > 24 ||
        sections.isEmpty ||
        sections.length > 16) {
      throw const FormatException('Invalid report bounds');
    }
    for (final source in sources) {
      if (!_keys(source, {'source_id', 'label', 'version', 'observed_at'}) ||
          source['source_id'] is! String ||
          !RegExp(r'^s[1-9][0-9]?$').hasMatch(source['source_id']) ||
          !sourceIds.add(source['source_id'] as String) ||
          !_text(source['label'], 200) ||
          source['version'] is! int ||
          source['version'] < 1 ||
          !_time(source['observed_at'])) {
        throw const FormatException('Invalid report source');
      }
    }
    for (final section in sections) {
      if (!_keys(section, {'heading', 'body', 'source_ids'}) ||
          !_text(section['heading'], 200) ||
          !_text(section['body'], 256 * 1024) ||
          section['source_ids'] is! List) {
        throw const FormatException('Invalid report section');
      }
      final refs = section['source_ids'] as List;
      if (refs.isEmpty ||
          refs.length > 64 ||
          refs.toSet().length != refs.length ||
          refs.any((ref) => ref is! String || !sourceIds.contains(ref))) {
        throw const FormatException('Invalid report citations');
      }
    }
    return ReportDeliveryPreview._(
        version, value['digest'] as String, _freeze(document) as Json);
  }

  static bool _keys(dynamic value, Set<String> keys) =>
      value is Map &&
      value.length == keys.length &&
      keys.every(value.containsKey);
  static bool _text(dynamic value, int limit) =>
      value is String && value.trim().isNotEmpty && value.length <= limit;
  static bool _time(dynamic value) =>
      _text(value, 100) && DateTime.tryParse(value as String) != null;
  static dynamic _freeze(dynamic value) => switch (value) {
        Map() => Map<String, dynamic>.unmodifiable(
            value.map((k, v) => MapEntry(k as String, _freeze(v)))),
        List() => List<dynamic>.unmodifiable(value.map(_freeze)),
        _ => value,
      };

  Json _selection(ReportDeliveryPreview seen) {
    if (seen.version != version) {
      throw const FormatException('Invalid selected report');
    }
    return {
      'version': version,
      'digest': seen.digest,
      if (archived) 'archived': true,
    };
  }

  Future<Json> publish(ReportDeliveryPreview seen, int days) async {
    if (![1, 7, 30].contains(days)) {
      throw const FormatException('Invalid expiry');
    }
    final value =
        _data(await _request('POST', '/reports/$reportId/shares', body: {
      ..._selection(seen),
      'confirmed': true,
      'expires_at': DateTime.now()
          .toUtc()
          .add(Duration(days: days))
          .subtract(const Duration(minutes: 1))
          .toIso8601String(),
    }));
    final path = value['public_path'], id = value['id'];
    if (id is! String ||
        !RegExp(r'^[A-Za-z0-9-]{1,36}$').hasMatch(id) ||
        path is! String ||
        !RegExp(r'^/api/v1/public/report-shares/[A-Za-z0-9_-]{20,100}$')
            .hasMatch(path)) {
      throw const FormatException('Invalid report share receipt');
    }
    final link = Uri.parse(_endpoint).resolve(path);
    if (link.origin != Uri.parse(_endpoint).origin) {
      throw const FormatException('Invalid share origin');
    }
    return {'id': id, 'link': link.toString()};
  }

  Future<void> revoke(String id) async {
    if (!RegExp(r'^[A-Za-z0-9-]{1,36}$').hasMatch(id)) {
      throw const FormatException('Invalid share id');
    }
    final value = _data(await _request('POST', '/shares/$id/revoke', body: {}));
    if (value['id'] != id ||
        !['revoked', 'expired', 'source_deleted'].contains(value['status'])) {
      throw const FormatException('Invalid report revocation');
    }
  }

  Future<Uint8List> download(
      ReportDeliveryPreview seen, ReportExportFormat format) async {
    final response = await _request(
        'GET', '/reports/$reportId/export.${format.name}',
        query: _selection(seen), format: format);
    final bytes = response.data,
        type = response.headers.value(Headers.contentTypeHeader)?.toLowerCase();
    if (type?.split(';').first.trim() != format.mimeType ||
        bytes is! List<int> ||
        bytes.isEmpty ||
        bytes.length > format.maxBytes) {
      throw const FormatException('Invalid report export');
    }
    if (format == ReportExportFormat.pdf) {
      if (bytes.length < 8 ||
          ascii.decode(bytes.take(5).toList(), allowInvalid: true) != '%PDF-') {
        throw const FormatException('Invalid report PDF');
      }
    } else {
      if (!RegExp(r'charset\s*=\s*"?utf-8"?(?:\s*;|\s*$)').hasMatch(type!) ||
          utf8.decode(bytes).trim().isEmpty) {
        throw const FormatException('Invalid report UTF-8');
      }
    }
    return Uint8List.fromList(bytes);
  }

  /// 页面显式选择历史模式时仍先检查原仓储，不能借此复活失效身份。
  ReportDeliveryRepository asArchived() {
    final selected =
        ReportDeliveryRepository(api, reportId, version, archived: true);
    if (!active) selected.close();
    return selected;
  }

  void cancelPending() {
    _generation++;
    for (final pending in _pending.toList()) {
      pending.cancel('Report delivery cleared');
    }
    _pending.clear();
  }

  void close() {
    _invalid = true;
    cancelPending();
  }
}
