import 'dart:typed_data';

import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../../core/private_download.dart';
import '../../core/resource.dart';

/// 一次用户意图持有一个键；网络结果未知时用原键重试。
/// 分片以 file id/index 幂等，不自动重新申请配额。只在确认回执后显示完成。
final class UploadSession {
  UploadSession(this.api)
      : token = api.token,
        identity = api.recordingIdentity,
        origin = api.dio.options.baseUrl;
  final Api api;
  final String? token, identity;
  final String origin;
  bool _stale = false;

  void check() {
    if (_stale ||
        token != api.token ||
        identity != api.recordingIdentity ||
        origin != api.dio.options.baseUrl) {
      _stale = true;
      throw ApiFailure('登录状态已变化，请重新打开页面');
    }
  }
}

class CommerceRepository extends Repository {
  CommerceRepository(super.api);

  PrivateDownload? readyDownload(Json row) {
    if (row
        case {
          'state': 'ready',
          'id': String id,
          'name': String name,
          'size_bytes': int size
        } when id.isNotEmpty && id != '.' && id != '..') {
      return PrivateDownload(
          api, '/files/${Uri.encodeComponent(id)}/download', name, size);
    }
    return null;
  }

  static int _sequence = 0;
  static String newKey() =>
      'mobile-${DateTime.now().microsecondsSinceEpoch}-${_sequence++}';
  Future<dynamic> command(String path, Json body, String key) =>
      write('POST', path, body, key: key);
  Future<void> uploadChunks(
    String id,
    Uint8List bytes,
    int chunkBytes,
    void Function(double) progress,
  ) async {
    final session = UploadSession(api);
    final state = await get('/files/$id/upload');
    session.check();
    final uploaded = Set<int>.from(state['uploaded_chunks'] as List? ?? []);
    for (int offset = 0, index = 0;
        offset < bytes.length;
        offset += chunkBytes, index++) {
      session.check();
      final end = (offset + chunkBytes).clamp(0, bytes.length);
      if (!uploaded.contains(index)) {
        // 原始字节，不使用 multipart；精确长度由服务端验证。
        final part = Uint8List.sublistView(bytes, offset, end);
        await api.dio.put<dynamic>(
          '/files/$id/chunks/$index',
          data: Stream.value(part),
          options: Options(
            headers: {
              'Authorization': 'Bearer ${api.token}',
              'Content-Type': 'application/octet-stream',
              'Content-Length': part.length,
            },
          ),
          onSendProgress: (sent, total) =>
              progress((offset + sent) / bytes.length),
        );
      }
      session.check();
      progress(end / bytes.length);
    }
    session.check();
    await command('/files/$id/confirm', {}, 'confirm-$id');
    session.check();
  }
}
