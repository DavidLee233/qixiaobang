bool get canStore => false;
bool get canRecord => false;
bool get canPlay => false;
Future<dynamic> invoke(String method, Map<String, dynamic>? arguments) =>
    throw UnsupportedError('当前平台不使用浏览器音频端口。');
