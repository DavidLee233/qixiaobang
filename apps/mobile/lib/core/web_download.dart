import 'dart:async';
import 'dart:typed_data';

import 'package:share_plus/share_plus.dart';

import 'web_download_stub.dart'
    if (dart.library.js_interop) 'web_download_browser.dart' as platform;

enum WebDelivery {
  cancelled('已取消'),
  requested('已请求浏览器下载，请在下载记录中核对。'),
  shared('系统分享流程已返回，请核对接收结果。');

  const WebDelivery(this.message);
  final String message;
}

/// 仅接收已授权的私有字节。文件名只供浏览器建议，不能选择目录或改变
/// 链接地址。清理控制字符、双向覆盖符和路径分隔符，保留中文及扩展名。
String downloadName(String name) {
  final safe = name
      .replaceAll(
          RegExp(r'[\x00-\x1f\x7f/\\:*?"<>|\u202a-\u202e\u2066-\u2069]'), '_')
      .trim()
      .replaceAll(RegExp(r'[. ]+$'), '');
  return safe.isEmpty ? '附件' : safe;
}

/// 导出使用文件分享，文件中心与凭证仅下载。浏览器无法确认用户最终
/// 是否接受保存对话框，因此 requested 只代表已向浏览器发起下载。
class WebDownload {
  const WebDownload({
    this.click = platform.clickDownload,
    this.release = platform.releaseDownload,
    this.share,
  });

  final void Function(String url, String name) click;
  final void Function(String url) release;
  final Future<ShareResult> Function(ShareParams)? share;

  Future<WebDelivery> deliver(String name, Uint8List bytes,
      {required bool Function() active,
      String mimeType = 'application/octet-stream',
      String? shareTitle}) async {
    if (!active()) return WebDelivery.cancelled;
    if (bytes.isEmpty) throw const FormatException('文件为空');
    final suggested = downloadName(name);
    // 锁定的 cross_file 在 Web 上为 XFile.fromData 创建一个 Blob URL。
    // 复用该 URL 下载，不再构造含正文的 data URI，也不把令牌拼入链接。
    final file = XFile.fromData(bytes, name: suggested, mimeType: mimeType);
    var clicked = false;
    try {
      if (shareTitle != null) {
        final params = ShareParams(
          files: [file],
          fileNameOverrides: [suggested],
          title: shareTitle,
          downloadFallbackEnabled: false,
          mailToFallbackEnabled: false,
        );
        try {
          final result = await (share ?? SharePlus.instance.share)(params);
          // Web 分享成功也可能只返回 unavailable。只有插件明确无法
          // 分享（关闭内置降级后抛出异常）才下载，取消和成功都不再发起副本。
          return result.status == ShareResultStatus.dismissed
              ? WebDelivery.cancelled
              : WebDelivery.shared;
        } catch (_) {
          // 浏览器不支持文件分享或没有瞬时用户激活时走下方下载分支。
        }
      }
      if (!active()) return WebDelivery.cancelled;
      click(file.path, suggested);
      clicked = true;
      return WebDelivery.requested;
    } finally {
      final url = file.path;
      if (clicked) {
        // click 返回时浏览器可能还在异步消费 URL。释放任务不依赖页面
        // 组件的生命周期，只保留 URL，离开页面也会执行。
        Timer(const Duration(seconds: 1), () => release(url));
      } else {
        release(url);
      }
    }
  }
}
