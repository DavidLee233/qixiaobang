import 'dart:typed_data';

import 'package:dio/dio.dart';

import 'api.dart';

/// 文件中心和行动历史各自由业务仓储选择已获授权的路径。这里只读
/// 当前版本的原始字节，拒绝跳转、错误页面、部分响应和长度不符的副本。
class PrivateDownload {
  PrivateDownload(this.api, this.path, this.name, this.size)
      : _token = api.token,
        _owner = api.recordingIdentity,
        _base = api.dio.options.baseUrl;

  final Api api;
  final String path, name, _base;
  final int size;
  final String? _token, _owner;

  bool get active =>
      _token != null &&
      _token.isNotEmpty &&
      _token == api.token &&
      _owner == api.recordingIdentity &&
      _base == api.dio.options.baseUrl;

  Future<Uint8List> read(CancelToken cancel) async {
    if (!active || cancel.isCancelled) throw ApiFailure('登录已变化，请重新打开页面。');
    if (size < 1 || size > 10 * 1024 * 1024) throw ApiFailure('文件大小异常。');
    try {
      final response = await api.dio.get<List<int>>(
        path,
        cancelToken: cancel,
        onReceiveProgress: (received, total) {
          if (received > size || total > size) cancel.cancel('文件大小不符');
        },
        options: Options(
          headers: {'Authorization': 'Bearer $_token'},
          responseType: ResponseType.bytes,
          followRedirects: false,
          maxRedirects: 0,
          validateStatus: (status) => status == 200,
          receiveDataWhenStatusError: false,
        ),
      );
      final data = response.data;
      final type = response.headers.value(Headers.contentTypeHeader);
      if (!active ||
          cancel.isCancelled ||
          response.isRedirect ||
          type?.split(';').first.trim().toLowerCase() !=
              'application/octet-stream' ||
          data == null ||
          data.length != size) {
        throw ApiFailure('文件不完整或授权已变化，请刷新后重试。');
      }
      return data is Uint8List ? data : Uint8List.fromList(data);
    } on DioException catch (error) {
      // WebSession 的拦截器已按发出时的身份处理 401。这里不再清除
      // 共享会话，也不显示服务端返回的敏感正文或重放请求。
      final status = error.response?.statusCode;
      throw ApiFailure(
          switch (status) {
            401 => '登录已失效，请重新登录。',
            403 || 404 || 410 => '文件已失效或无权下载，请刷新后核对。',
            _ => '下载未完成，请刷新后重试。',
          },
          status: status);
    }
  }
}
