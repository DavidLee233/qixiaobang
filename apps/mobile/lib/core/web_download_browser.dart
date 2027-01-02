import 'dart:js_interop';

@JS('document.createElement')
external _Anchor _create(JSString tag);

@JS('document.body.appendChild')
external void _append(_Anchor anchor);

@JS('URL.revokeObjectURL')
external void _revoke(JSString url);

extension type _Anchor(JSObject _) implements JSObject {
  external set href(JSString value);
  external set download(JSString value);
  external set hidden(bool value);
  external void click();
  external void remove();
}

void clickDownload(String url, String name) {
  if (!url.startsWith('blob:')) throw const FormatException('无效的临时文件');
  final anchor = _create('a'.toJS)
    ..hidden = true
    ..href = url.toJS
    ..download = name.toJS;
  try {
    _append(anchor);
    anchor.click();
  } finally {
    anchor.remove();
  }
}

void releaseDownload(String url) => _revoke(url.toJS);
