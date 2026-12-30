// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'app_theme.dart';
import 'phone_ui.dart';
import 'resource.dart';
import 'widgets.dart';

/// 首页列表共用原有仓储与模型。非手机端和情报记录仍使用通用 DataPage。
Widget mainListPage({
  required String title,
  required ResourceModel model,
  required Widget Function(BuildContext, ResourceModel) content,
  bool usePhoneLayout = true,
}) {
  if (!phoneHost || !usePhoneLayout) {
    return DataPage(title: title, model: model, content: content);
  }
  return PhoneSurface(
    child: _PhoneListPage(title: title, model: model, content: content),
  );
}

class _PhoneListPage extends StatefulWidget {
  final String title;
  final ResourceModel model;
  final Widget Function(BuildContext, ResourceModel) content;

  const _PhoneListPage({
    required this.title,
    required this.model,
    required this.content,
  });

  @override
  State<_PhoneListPage> createState() => _PhoneListState();
}

/// 与 DataPage 一样，首次挂载读取一次，切换入口、刷新布局时沿用同一模型。
/// 请求代际、过滤条件、派生统计和写入回执都由原模型处理，页面不补发写请求。
class _PhoneListState extends State<_PhoneListPage>
    with WidgetsBindingObserver, WorkspaceSync<_PhoneListPage> {
  @override
  late final ResourceModel model = widget.model;

  @override
  void initState() {
    super.initState();
    model.load();
  }

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: model,
        builder: (context, _) {
          final side = MediaQuery.sizeOf(context).width < 360 ? 14.0 : 20.0;
          return Scaffold(
            appBar: AppBar(
              titleSpacing: side,
              title: Text(widget.title),
              actions: [
                IconButton(
                  tooltip: '刷新',
                  onPressed: model.loading ? null : () => model.load(),
                  icon: const Icon(Icons.refresh),
                ),
                const SizedBox(width: 6),
              ],
            ),
            body: RefreshIndicator(
              onRefresh: () => model.load(),
              child: ListView(
                keyboardDismissBehavior:
                    ScrollViewKeyboardDismissBehavior.onDrag,
                physics: const AlwaysScrollableScrollPhysics(),
                padding: EdgeInsets.fromLTRB(side, 10, side, 24),
                children: [
                  if (model.loading)
                    const LinearProgressIndicator(semanticsLabel: '加载中'),
                  if (model.error != null)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 12),
                      child: Card(
                        child: Padding(
                          padding: const EdgeInsets.fromLTRB(16, 14, 16, 6),
                          child: Column(children: [
                            Text('${model.error}',
                                style:
                                    const TextStyle(color: PhoneColors.danger)),
                            TextButton(
                              onPressed: () => model.load(),
                              child: const Text('重试'),
                            ),
                          ]),
                        ),
                      ),
                    ),
                  if (model.data != null) widget.content(context, model),
                  if (model.paginated && model.data != null)
                    PhonePager(
                      page: model.currentPage,
                      previous: model.loading || !model.hasPrevious
                          ? null
                          : () => model.movePage(-1),
                      next: !model.hasNext ? null : () => model.movePage(1),
                    ),
                  if (!model.loading &&
                      model.error == null &&
                      model.data == null)
                    const PhoneEmpty(Icons.inbox_outlined, '暂无数据'),
                ],
              ),
            ),
          );
        },
      );
}

/// 分页按钮大字号时自动折行。可翻页条件由调用方给出，记忆仍走独立页码协议。
class PhonePager extends StatelessWidget {
  final int page;
  final VoidCallback? previous, next;

  const PhonePager({super.key, required this.page, this.previous, this.next});

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(top: 8),
        child: Wrap(
          alignment: WrapAlignment.center,
          crossAxisAlignment: WrapCrossAlignment.center,
          spacing: 12,
          children: [
            TextButton(onPressed: previous, child: const Text('上一页')),
            Text('第 $page 页', style: Theme.of(context).textTheme.bodySmall),
            TextButton(onPressed: next, child: const Text('下一页')),
          ],
        ),
      );
}
