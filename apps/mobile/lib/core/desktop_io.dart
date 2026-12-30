import 'dart:io';
import 'dart:typed_data';

Future<void> writeDesktopBytes(String path, Uint8List data) async {
  await File(path).writeAsBytes(data, flush: true);
}
