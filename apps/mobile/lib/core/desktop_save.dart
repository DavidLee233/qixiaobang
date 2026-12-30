import 'dart:typed_data';
import 'package:file_picker/file_picker.dart';
import 'desktop_io_stub.dart' if (dart.library.io) 'desktop_io.dart';

/// 选择框打开期间可能退出、切换身份或预览版本。只有原授权仍有效时，
/// 才写入用户最终选定的位置。服务端文件名仅作建议，不能指定保存路径。
Future<bool> saveDesktopCopy(String name, Uint8List data,
    {required bool Function() active,
    Future<String?> Function(String)? choose}) async {
  if (!active()) return false;
  final safe = name.replaceAll(RegExp(r'[\x00-\x1f/\\:*?"<>|]'), '_').trim();
  final suggested =
      safe.isEmpty || safe == '.' || safe == '..' ? 'download' : safe;
  final path = choose != null
      ? await choose(suggested)
      : await FilePicker.platform
          .saveFile(fileName: suggested, dialogTitle: '另存为');
  if (path == null || path.isEmpty || !active()) return false;
  await writeDesktopBytes(path, data);
  return true;
}
