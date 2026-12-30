import 'dart:typed_data';

import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../tasks/report_plan.dart';

const _maxBytes = 10 * 1024 * 1024;

String evidenceSize(int size) => size < 1024
    ? '$size B'
    : size < 1024 * 1024
        ? '${(size / 1024).toStringAsFixed(1)} KiB'
        : '${(size / 1024 / 1024).toStringAsFixed(1)} MiB';

/// 候选来自本人文件分页，头像即使是图片也不可选。只提交文件编号，
/// 文件权属、就绪状态及实际字节由服务端在绑定的事务里再次核对。
class EvidenceDocument {
  final String id, name;
  final int size;
  const EvidenceDocument._(this.id, this.name, this.size);

  static EvidenceDocument? fromFile(Json row) {
    if (row
        case {
          'purpose': 'document',
          'state': 'ready',
          'id': String id,
          'name': String name,
          'size_bytes': int size,
        }
        when id.trim().isNotEmpty &&
            name.trim().isNotEmpty &&
            size > 0 &&
            size <= _maxBytes) {
      return EvidenceDocument._(id, name, size);
    }
    return null;
  }
}

/// 历史仅含可展示的附件摘要。下载定位是行动和该次提交的事件版本，
/// 不能拿最近一次版本替换，也不使用负责人的私有文件接口。
typedef EvidenceAttachment = ({
  int version,
  String name,
  int size,
  String digest
});

Future<Uint8List> readEvidence(
    TaskSessionRepository session, String path, int size) async {
  final api = session.api;
  void check() {
    if (!session.active || (api.token ?? '').isEmpty) {
      throw ApiFailure('登录已变化，请重新打开行动中心', status: 401);
    }
  }

  check();
  if (size <= 0 || size > _maxBytes) throw ApiFailure('附件大小异常');
  try {
    final response = await api.dio.get<ResponseBody>(path,
        options: Options(
          headers: {'Authorization': 'Bearer ${api.token}'},
          responseType: ResponseType.stream,
          followRedirects: false,
          validateStatus: (status) => status == 200,
          receiveDataWhenStatusError: false,
        ));
    // 不缓存到临时目录。逐段限长，拒绝截断回执；换号时取消余下的读取。
    final bytes = BytesBuilder(copy: false);
    await for (final part in response.data!.stream) {
      check();
      if (bytes.length + part.length > size) throw ApiFailure('附件大小不符，请刷新行动');
      bytes.add(part);
    }
    check();
    if (bytes.length != size) throw ApiFailure('附件不完整，请重新下载');
    return bytes.takeBytes();
  } on DioException catch (e) {
    check();
    final status = e.response?.statusCode;
    if (status == 401) await api.onUnauthorized?.call();
    throw ApiFailure(
        switch (status) {
          401 => '登录已失效',
          403 || 404 => '附件已失效或无权下载，请刷新行动',
          _ => '附件下载失败，请稍后重试',
        },
        status: status);
  }
}
