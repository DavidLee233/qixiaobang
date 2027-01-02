import 'dart:js_interop';
import 'package:flutter/services.dart';

@JS('window.qxbAudio')
external _Audio? get _audio;

extension type _Audio(JSObject _) implements JSObject {
  external bool get canStore;
  external bool get canRecord;
  external bool get canPlay;
  external JSPromise<JSAny?> invoke(JSString method, JSAny? arguments);
}

bool get canStore => _audio?.canStore ?? false;
bool get canRecord => _audio?.canRecord ?? false;
bool get canPlay => _audio?.canPlay ?? false;

/// 保持原端口的 Map 和 Uint8List 约定，所有时长、字节和分段仍由 Dart 复核。
Future<dynamic> invoke(String method, Map<String, dynamic>? arguments) async {
  final audio = _audio;
  if (audio == null) throw PlatformException(code: 'audio_unavailable');
  final result = await audio.invoke(method.toJS, arguments?.jsify()).toDart;
  final value = result.dartify();
  if (value is Map && value['error'] is String) {
    throw PlatformException(code: value['error'] as String);
  }
  return value;
}
