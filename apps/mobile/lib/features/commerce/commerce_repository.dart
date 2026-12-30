import 'dart:typed_data';

import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../../core/resource.dart';

/// 一次用户意图持有一个键；网络结果未知时用原键重试。
/// 分片以 file id/index 幂等，不自动重新申请配额。只在确认回执后显示完成。
class CommerceRepository extends Repository {
  CommerceRepository(super.api);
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
    final state = await get('/files/$id/upload');
    final uploaded = Set<int>.from(state['uploaded_chunks'] as List? ?? []);
    for (int offset = 0, index = 0;
        offset < bytes.length;
        offset += chunkBytes, index++) {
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
      progress(end / bytes.length);
    }
    await command('/files/$id/confirm', {}, 'confirm-$id');
  }
}
