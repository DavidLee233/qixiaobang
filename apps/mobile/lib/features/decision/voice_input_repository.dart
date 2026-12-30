import 'package:dio/dio.dart';
import '../../core/api.dart';

/// 页面作用域传输端口。固定身份、地址与取消令牌，不跟随跳转，不重放写请求。
/// 旧身份的迟到401不能触发全局退出；上层仅收到成功数据或固定异常，不显示上游正文。
class VoiceInputRepository {
  final Api api;
  final String? _token;
  final String? _identity;
  final String _endpoint;
  bool _closed = false;
  bool _invalid = false;
  final _pending = <CancelToken>{};
  VoiceInputRepository(this.api)
      : _token = api.token,
        _identity = api.recordingIdentity,
        _endpoint = api.dio.options.baseUrl;
  bool get active {
    if (_closed || _invalid) return false;
    if (_token != null &&
        _token.isNotEmpty &&
        api.token == _token &&
        api.recordingIdentity == _identity &&
        api.dio.options.baseUrl == _endpoint) {
      return true;
    }
    // 一旦观察到失效即永久关闭本页租约；切回原值也不能接收旧请求结果。
    // 新会话须重新打开页面，才能使用原身份分区中的恢复定位。
    _invalid = true;
    return false;
  }

  Future<Json> _request(String method, String path,
      {Json? body, Json? query}) async {
    if (!active) throw const FormatException();
    final cancel = CancelToken();
    _pending.add(cancel);
    try {
      final response = await api.dio.request<dynamic>('$_endpoint$path',
          data: body,
          queryParameters: query,
          cancelToken: cancel,
          options: Options(
              method: method,
              followRedirects: false,
              maxRedirects: 0,
              headers: {'Authorization': 'Bearer $_token'}));
      if (!active ||
          !{200, 201}.contains(response.statusCode) ||
          response.data is! Map ||
          (response.data as Map)['data'] is! Map) {
        throw const FormatException();
      }
      return Map<String, dynamic>.from(response.data['data'] as Map);
    } finally {
      _pending.remove(cancel);
    }
  }

  String _id(String value) {
    if (!RegExp(r'^[A-Za-z0-9-]{1,36}$').hasMatch(value)) {
      throw const FormatException();
    }
    return value;
  }

  Future<Json> create(String key, Json source) =>
      _request('POST', '/voice-transcriptions', body: {
        'title': '短语音转写',
        'request_key': key,
        'source': Map<String, dynamic>.from(source),
        'confirmed': true,
      });
  Future<Json> read(String id) => _request('GET', '/tasks/${_id(id)}');
  Future<Json> lookup(String key) =>
      _request('GET', '/voice-transcriptions', query: {'request_key': key});
  Future<Json> action(String id, String action, int version) {
    if (!{'retry', 'cancel'}.contains(action)) throw const FormatException();
    return _request('POST', '/tasks/${_id(id)}/$action',
        body: {'version': version});
  }

  void close() {
    _closed = true;
    for (final cancel in _pending) {
      cancel.cancel();
    }
    _pending.clear();
  }
}
