import 'dart:convert';

import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../../core/resource.dart';

/// A page-scoped transport: never sends an old meeting's intent with a new
/// identity or endpoint, follows redirects, or retries a mutation automatically.
class MeetingLifecycleRepository {
  final Api api;
  final String meetingId;
  final String? _token;
  final String _endpoint;
  final _pending = <CancelToken>{};
  bool _closed = false;

  MeetingLifecycleRepository(this.api, this.meetingId)
      : _token = api.token,
        _endpoint = api.dio.options.baseUrl;

  bool get active =>
      !_closed &&
      _token != null &&
      _token.isNotEmpty &&
      api.token == _token &&
      api.dio.options.baseUrl == _endpoint;

  Future<Json> _request(String method, String path,
      {Json? body, Json? query}) async {
    if (!active) throw ApiFailure('会话已变化，请返回会议列表重新打开。');
    final cancel = CancelToken();
    _pending.add(cancel);
    try {
      final response = await api.dio.request<dynamic>('$_endpoint$path',
          data: body,
          queryParameters: query,
          cancelToken: cancel,
          options: Options(
              method: method,
              headers: {'Authorization': 'Bearer $_token'},
              followRedirects: false,
              maxRedirects: 0));
      if (!active) throw ApiFailure('会话已变化，请返回会议列表重新打开。');
      final envelope = response.data;
      if (response.isRedirect ||
          response.statusCode != 200 ||
          envelope is! Map ||
          envelope['data'] is! Map) {
        throw const FormatException('Invalid meeting response');
      }
      return Map<String, dynamic>.from(envelope['data'] as Map);
    } on DioException catch (e) {
      // No global unauthorized callback: a late old-session 401 must not log a
      // newly signed-in person out. Server text is deliberately never surfaced.
      final payload = e.response?.data;
      final request = payload is Map ? payload['request_id'] : null;
      final error = payload is Map ? payload['error'] : null;
      final code = error is Map ? error['code'] : null;
      throw ApiFailure('会议请求未完成。',
          status: e.response?.statusCode,
          code: code is String && RegExp(r'^[a-zA-Z0-9_]{1,64}$').hasMatch(code)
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

  Json _task(Json value) {
    final normalized = Repository.normalize(value) as Json;
    if (normalized['id'] != meetingId ||
        normalized['title'] is! String ||
        normalized['status'] is! String ||
        normalized['version'] is! int ||
        (normalized['version'] as int) < 1) {
      throw const FormatException('Invalid meeting task');
    }
    return normalized;
  }

  Future<Json> read() async =>
      _task(await _request('GET', '/tasks/$meetingId'));

  /// 会议只授权建立候选；实际模型外发和事实保存各有后续独立确认。
  /// 读取用于未知写入后的核对，不自动补发POST。
  Future<Json> memoryCandidates(int version) async =>
      _request('GET', '/meetings/$meetingId/memory-candidates',
          query: {'version': version});

  Future<Json> authorizeMemoryCandidates(int version) async =>
      _request('POST', '/meetings/$meetingId/memory-candidates',
          body: {'version': version, 'confirmed': true});

  Future<Json> rename(int version, String title) async =>
      _task(await _request('PATCH', '/meetings/$meetingId',
          body: {'version': version, 'title': title}));

  Future<void> delete(int version) async {
    final result = await _request('DELETE', '/meetings/$meetingId',
        query: {'version': version});
    if (result['id'] != meetingId || result['status'] != 'deleted') {
      throw const FormatException('Invalid meeting deletion receipt');
    }
  }

  Future<String> export() async {
    final result = await _request('GET', '/meetings/$meetingId/export');
    final text = result['content'];
    if (result['filename'] != 'meeting.txt' ||
        result['media_type'] != 'text/plain' ||
        text is! String ||
        text.trim().isEmpty ||
        utf8.encode(text).length > 1024 * 1024) {
      throw const FormatException('Invalid meeting export');
    }
    return text;
  }

  void close() {
    _closed = true;
    for (final cancel in _pending.toList()) {
      cancel.cancel('Meeting page closed');
    }
    _pending.clear();
  }
}

String meetingLifecycleError(Object failure) {
  var message = failure is FormatException
      ? '会议响应不完整，请刷新核对；不要重复提交。'
      : '操作结果尚未确认，请刷新核对当前状态；不会自动重复提交。';
  if (failure is ApiFailure) {
    message = switch (failure.status) {
      401 => '登录已失效，请重新登录后打开会议。',
      403 => '没有管理或导出这份会议的权限。',
      404 => '会议或来源已失效，请返回列表核对。',
      409 => '会议版本或状态已变化，请刷新核对后再操作。',
      422 => '会议信息未通过校验，请检查名称和当前状态。',
      _ => message,
    };
    message = switch (failure.code) {
      'memory_disabled' => '记忆方式已关闭，请先在设置中选择候选确认；不会自动修改设置。',
      'meeting_transcript_required' => '会议缺少有效原转写，不能从纪要结论建立记忆。',
      'candidate_stale' => '会议或授权已变化，旧候选不可再次授权或确认。',
      _ => message,
    };
    if (failure.requestId != null) {
      message += '\n请求编号：${failure.requestId}';
    }
  }
  return message;
}
