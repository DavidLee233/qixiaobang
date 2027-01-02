import 'dart:async';
import 'dart:js_interop';
import 'dart:typed_data';

import 'package:dio/dio.dart';

@JS('window.fetch')
external JSPromise<_Response> _fetch(JSString url, JSObject init);

@JS('AbortController')
extension type _AbortController._(JSObject _) implements JSObject {
  external _AbortController();
  external JSObject get signal;
  external void abort();
}

extension type _Response(JSObject _) implements JSObject {
  external int get status;
  external _Headers get headers;
  external _Body? get body;
}
extension type _Headers(JSObject _) implements JSObject {
  external JSString? get(JSString name);
}
extension type _Body(JSObject _) implements JSObject {
  external _Reader getReader();
}
extension type _Reader(JSObject _) implements JSObject {
  external JSPromise<_Chunk> read();
  external void releaseLock();
}
extension type _Chunk(JSObject _) implements JSObject {
  external bool get done;
  external JSUint8Array get value;
}

HttpClientAdapter chatStreamAdapter(HttpClientAdapter original) =>
    _ChatStreamAdapter(original);

/// 浏览器默认 XHR 等完整响应才交给 Dio。只替换对话 SSE 的底层读取，保留
/// WebSession 请求、响应、401 拦截器及 Dio 的分块超时和取消；其他请求照旧。
class _ChatStreamAdapter implements HttpClientAdapter {
  final HttpClientAdapter original;
  final _connections = <_AbortController>{};
  _ChatStreamAdapter(this.original);

  @override
  Future<ResponseBody> fetch(RequestOptions options,
      Stream<Uint8List>? requestStream, Future<void>? cancelFuture) async {
    if (options.extra['chatStream'] != true) {
      return original.fetch(options, requestStream, cancelFuture);
    }
    final uri = options.uri;
    final auth = options.headers['Authorization'];
    if (options.method != 'GET' ||
        uri.origin != Uri.base.origin ||
        !RegExp(r'^/api/v1/chat-runs/[a-zA-Z0-9_-]+/stream$')
            .hasMatch(uri.path) ||
        auth is! String ||
        !auth.startsWith('Bearer ')) {
      throw DioException(
          requestOptions: options, type: DioExceptionType.cancel);
    }
    final controller = _AbortController();
    _connections.add(controller);
    void abort() {
      if (_connections.remove(controller)) controller.abort();
    }

    unawaited(cancelFuture?.then((_) => abort()));
    try {
      final response = await _fetch(
              uri.toString().toJS,
              {
                'mode': 'same-origin',
                'redirect': 'error',
                'cache': 'no-store',
                'credentials': 'omit',
                'signal': controller.signal,
                'headers': {
                  'Accept': 'text/event-stream',
                  'Authorization': auth
                },
              }.jsify() as JSObject)
          .toDart
          .timeout(options.connectTimeout ?? const Duration(seconds: 15));
      final contentType =
          response.headers.get('content-type'.toJS)?.toDart ?? '';
      final body = response.body;
      if (response.status != 200 ||
          body == null ||
          contentType.split(';').first.trim().toLowerCase() !=
              'text/event-stream') {
        // 不缓存登录页、代理错误或无权限响应。保留状态码供原会话拦截器处理。
        abort();
        return ResponseBody(const Stream.empty(), response.status);
      }
      final reader = body.getReader();
      Stream<Uint8List> chunks() async* {
        try {
          while (_connections.contains(controller)) {
            final chunk = await reader.read().toDart;
            if (chunk.done) return;
            yield chunk.value.toDart;
          }
        } catch (_) {
          // AbortController 会拒绝正在等待的 read()。主动取消时 Dio 已关闭订阅，
          // 不再向它发送第二个网络异常，也不能把取消解释为需要重连的断流。
          if (!_connections.contains(controller) ||
              options.cancelToken?.isCancelled == true) {
            return;
          }
          throw DioException.connectionError(
              requestOptions: options, reason: '对话流连接中断');
        } finally {
          reader.releaseLock();
          abort();
        }
      }

      return ResponseBody(chunks(), response.status,
          headers: {
            'content-type': [contentType]
          },
          onClose: abort);
    } catch (_) {
      abort();
      throw DioException.connectionError(
          requestOptions: options, reason: '对话流连接失败');
    }
  }

  @override
  void close({bool force = false}) {
    for (final connection in _connections) {
      connection.abort();
    }
    _connections.clear();
    original.close(force: force);
  }
}
