export 'web_coordination_stub.dart'
    if (dart.library.js_interop) 'web_coordination_browser.dart';

/// 只在实际浏览器入口装配。事件只用于提示重新读密文，绝不传递令牌或身份。
abstract interface class WebCoordination {
  Future<void> exclusive(Future<void> Function() action);
  void Function() listen(void Function() changed);

  /// 只记录本标签曾使用的随机登录编号。刷新同一标签不能接管另一登录。
  String? get previousLogin;
  void rememberLogin(String value);
}

/// 仅信任浏览器提供的页面来源。路径、哈希路由、查询、编译参数及旧版
/// endpoint 均不能选择凭据的接收方。10.0.2.2 是原生模拟器特例。
String webApiBase(Uri page) {
  final host = page.host;
  final loopback = host == 'localhost' ||
      host == '::1' ||
      (host.startsWith('127.') &&
          host.split('.').length == 4 &&
          host.split('.').every((part) =>
              RegExp(r'^(0|[1-9][0-9]{0,2})$').hasMatch(part) &&
              int.parse(part) <= 255));
  if (host.isEmpty ||
      page.userInfo.isNotEmpty ||
      !(page.scheme == 'https' || page.scheme == 'http' && loopback)) {
    return '';
  }
  return '${page.origin}/api/v1';
}
