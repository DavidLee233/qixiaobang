import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import '../../core/resource.dart';

/// 只以用户明确选中的消息ID请求服务端预览；不发送隐藏上下文。
/// 链接仅来自当前API同源public_path，不把访问令牌拼进URL。
class ShareModel extends ChangeNotifier {
  final Repository repository;
  final String conversationId;
  final List<String> messageIds;
  dynamic preview;
  String? link;
  Object? error;
  bool busy = false, closed = false;
  ShareModel(this.repository, this.conversationId, this.messageIds);
  void signal() {
    if (!closed) notifyListeners();
  }

  Json get selection =>
      {'conversation_id': conversationId, 'message_ids': messageIds};
  Future<void> loadPreview() async {
    busy = true;
    error = null;
    signal();
    try {
      if (messageIds.isEmpty ||
          messageIds.length > 100 ||
          messageIds.toSet().length != messageIds.length) {
        throw ApiFailure('请选择1到100条不同消息');
      }
      preview = await repository.write('POST', '/shares/preview', selection);
    } catch (e) {
      error = e;
    } finally {
      busy = false;
      signal();
    }
  }

  Future<void> create(int days) async {
    if (busy || link != null || preview == null) return;
    busy = true;
    error = null;
    signal();
    try {
      final result = await repository.write('POST', '/shares', {
        ...selection,
        'expires_at': DateTime.now()
            .toUtc()
            .add(Duration(days: days))
            .subtract(const Duration(minutes: 1))
            .toIso8601String()
      });
      final path = result['public_path'] as String?;
      if (path == null || !path.startsWith('/api/v1/public/shares/')) {
        throw ApiFailure('分享回执缺少有效阅读路径');
      }
      final base = Uri.parse(repository.api.dio.options.baseUrl);
      final target = base.resolve(path);
      if (target.origin != base.origin) throw ApiFailure('分享回执不属于当前服务');
      link = target.toString();
    } catch (e) {
      error = e;
    } finally {
      busy = false;
      signal();
    }
  }

  @override
  void dispose() {
    closed = true;
    preview = null;
    link = null;
    super.dispose();
  }
}
