import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../../core/private_identity_scope.dart';

/// 页面冻结会话、稳定身份及服务地址；观察到变化后永久失效，不接受切回复活。
/// 不跟随重定向、不重试写请求、不持久保存正文、公开令牌或 PDF 字节。
class MeetingDeliveryRepository {
  final Api api;
  final String meetingId;
  final String? _token, _scope;
  final String _endpoint;
  final _pending = <CancelToken>{};
  bool _invalid = false;
  static const maxPdfBytes = 4 * 1024 * 1024;

  MeetingDeliveryRepository(this.api, this.meetingId)
      : _token = api.token,
        _scope = privateIdentityScope(api),
        _endpoint = api.dio.options.baseUrl;

  bool get active {
    if (_token == null ||
        _token.isEmpty ||
        _scope == null ||
        api.token != _token ||
        privateIdentityScope(api) != _scope ||
        api.dio.options.baseUrl != _endpoint) {
      _invalid = true;
    }
    return !_invalid;
  }

  Future<Response<dynamic>> _request(String method, String path,
      {Json? body, Json? query, bool binary = false}) async {
    if (!active) throw ApiFailure('会话已变化，请重新打开会议。');
    final cancel = CancelToken();
    _pending.add(cancel);
    try {
      final response = await api.dio.request<dynamic>('$_endpoint$path',
          data: body,
          queryParameters: query,
          cancelToken: cancel,
          onReceiveProgress: binary
              ? (received, total) {
                  if (received > maxPdfBytes || total > maxPdfBytes) {
                    cancel.cancel('PDF exceeds delivery limit');
                  }
                }
              : null,
          options: Options(
              method: method,
              headers: {'Authorization': 'Bearer $_token'},
              responseType: binary ? ResponseType.bytes : ResponseType.json,
              followRedirects: false,
              maxRedirects: 0));
      if (!active) throw ApiFailure('会话已变化，请重新打开会议。');
      if (response.isRedirect ||
          response.statusCode !=
              (method == 'POST' && path.endsWith('/shares') ? 201 : 200)) {
        throw const FormatException('Invalid delivery status');
      }
      return response;
    } on DioException catch (failure) {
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
      throw ApiFailure('会议交付请求未完成。',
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
    final envelope = response.data;
    if (envelope is! Map || envelope['data'] is! Map) {
      throw const FormatException('Invalid delivery envelope');
    }
    return Map<String, dynamic>.from(envelope['data'] as Map);
  }

  Future<Json> preview(bool transcript) async {
    final value = _data(await _request(
        'POST', '/meetings/$meetingId/delivery-preview',
        body: {'include_transcript': transcript}));
    final document = value['document'];
    if (value['version'] is! int ||
        value['version'] < 1 ||
        value['digest'] is! String ||
        !RegExp(r'^[a-f0-9]{64}$').hasMatch(value['digest']) ||
        document is! Map ||
        document['title'] is! String ||
        document['sections'] is! List ||
        document['action_items'] is! List ||
        document['transcript'] is! List ||
        (!transcript && (document['transcript'] as List).isNotEmpty) ||
        utf8.encode(jsonEncode(value)).length > 270 * 1024) {
      throw const FormatException('Invalid meeting preview');
    }
    bool optionalText(dynamic value) => value == null || value is String;
    final sections = document['sections'] as List,
        actions = document['action_items'] as List,
        segments = document['transcript'] as List;
    if (sections.isEmpty ||
        sections.length > 16 ||
        actions.length > 64 ||
        segments.length > 512 ||
        sections.any((value) =>
            value is! Map ||
            value['heading'] is! String ||
            value['body'] is! String) ||
        actions.any((value) =>
            value is! Map ||
            value['action'] is! String ||
            !optionalText(value['owner']) ||
            !optionalText(value['due_at'])) ||
        segments.any((value) =>
            value is! Map ||
            value['segment_id'] is! String ||
            value['content'] is! String ||
            value['start_ms'] is! int ||
            value['end_ms'] is! int ||
            value['start_ms'] < 0 ||
            value['end_ms'] < value['start_ms'] ||
            !optionalText(value['speaker_label']))) {
      throw const FormatException('Invalid meeting content');
    }
    // 深拷贝阻止可变响应被调用方/测试适配器在确认前替换。
    return Map<String, dynamic>.from(jsonDecode(jsonEncode(value)) as Map);
  }

  Future<Json> publish(Json preview, bool transcript, int days) async {
    if (![1, 7, 30].contains(days)) {
      throw const FormatException('Invalid expiry');
    }
    final result =
        _data(await _request('POST', '/meetings/$meetingId/shares', body: {
      'version': preview['version'],
      'digest': preview['digest'],
      'include_transcript': transcript,
      'confirmed': true,
      'expires_at': DateTime.now()
          .toUtc()
          .add(Duration(days: days))
          .subtract(const Duration(minutes: 1))
          .toIso8601String(),
    }));
    final path = result['public_path'], id = result['id'];
    if (id is! String ||
        !RegExp(r'^[A-Za-z0-9-]{1,36}$').hasMatch(id) ||
        path is! String ||
        !RegExp(r'^/api/v1/public/meeting-shares/[A-Za-z0-9_-]{20,100}$')
            .hasMatch(path)) {
      throw const FormatException('Invalid publication receipt');
    }
    final base = Uri.parse(_endpoint),
        link = Uri.parse(_endpoint).resolve(path);
    if (link.origin != base.origin) {
      throw const FormatException('Invalid public origin');
    }
    return {'id': id, 'link': link.toString()};
  }

  Future<void> revoke(String id) async {
    if (!RegExp(r'^[A-Za-z0-9-]{1,36}$').hasMatch(id)) {
      throw const FormatException('Invalid share');
    }
    final result =
        _data(await _request('POST', '/shares/$id/revoke', body: {}));
    if (result['id'] != id ||
        !['revoked', 'expired', 'source_deleted'].contains(result['status'])) {
      throw const FormatException('Invalid revocation receipt');
    }
  }

  Future<Uint8List> pdf(Json preview, bool transcript) async {
    final result = await _request('GET', '/meetings/$meetingId/export.pdf',
        binary: true,
        query: {
          'version': preview['version'],
          'digest': preview['digest'],
          'include_transcript': transcript,
        });
    final bytes = result.data;
    if (result.headers.value(Headers.contentTypeHeader)?.split(';').first !=
            'application/pdf' ||
        bytes is! List<int> ||
        bytes.length < 8 ||
        bytes.length > maxPdfBytes ||
        ascii.decode(bytes.take(5).toList(), allowInvalid: true) != '%PDF-') {
      throw const FormatException('Invalid PDF delivery');
    }
    return Uint8List.fromList(bytes);
  }

  void close() {
    _invalid = true;
    for (final pending in _pending.toList()) {
      pending.cancel('Meeting delivery closed');
    }
    _pending.clear();
  }
}
