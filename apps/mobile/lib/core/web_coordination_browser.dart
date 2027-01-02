import 'dart:js_interop';

import 'web_coordination.dart';

@JS('navigator.locks.request')
external JSPromise<JSAny?> _request(JSString name, JSFunction action);

@JS('window.addEventListener')
external void _listen(JSString event, JSFunction callback);

@JS('window.removeEventListener')
external void _remove(JSString event, JSFunction callback);

@JS('window.sessionStorage.getItem')
external JSString? _readTab(JSString key);

@JS('window.sessionStorage.setItem')
external void _writeTab(JSString key, JSString value);

WebCoordination browserCoordination() => _BrowserCoordination();

class _BrowserCoordination implements WebCoordination {
  @override
  String? get previousLogin => _readTab('qxb.loginId'.toJS)?.toDart;

  @override
  void rememberLogin(String value) => _writeTab('qxb.loginId'.toJS, value.toJS);

  @override
  Future<void> exclusive(Future<void> Function() action) async {
    // 让浏览器持锁直到异步刷新及密文落盘全部完成。页面关闭由宿主释放锁。
    // 原样传回 Dart 异常，避免跨 JS Promise 后丢失 401 和设备上限等业务码。
    Object? failure;
    StackTrace? trace;
    Future<void> run() async {
      try {
        await action();
      } catch (error, stack) {
        failure = error;
        trace = stack;
      }
    }

    await _request('qxb.session'.toJS, ((JSAny? _) => run().toJS).toJS).toDart;
    if (failure != null) Error.throwWithStackTrace(failure!, trace!);
  }

  @override
  void Function() listen(void Function() changed) {
    final callback = ((JSAny? _) => changed()).toJS;
    const signals = ['storage', 'pageshow', 'focus', 'visibilitychange'];
    for (final event in signals) {
      _listen(event.toJS, callback);
    }
    return () {
      for (final event in signals) {
        _remove(event.toJS, callback);
      }
    };
  }
}
