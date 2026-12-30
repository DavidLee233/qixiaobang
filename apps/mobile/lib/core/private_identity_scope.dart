import 'dart:convert';

import 'api.dart';

/// 本机私有恢复分区只认服务端签发的稳定身份；令牌刷新不改变分区。
/// 禁止带凭据、查询或片段的端点，规范化尾斜线；用途由各仓储另加命名空间。
String? privateIdentityScope(Api api) {
  final identity = api.recordingIdentity;
  final uri = Uri.tryParse(api.dio.options.baseUrl);
  if (identity == null ||
      identity.trim().isEmpty ||
      uri == null ||
      !['http', 'https'].contains(uri.scheme) ||
      uri.host.isEmpty ||
      uri.userInfo.isNotEmpty ||
      uri.hasQuery ||
      uri.hasFragment) {
    return null;
  }
  final endpoint =
      uri.replace(path: uri.path.replaceFirst(RegExp(r'/+$'), '')).toString();
  return jsonEncode([endpoint, identity]);
}
