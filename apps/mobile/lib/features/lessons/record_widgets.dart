// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../matters/matter_widgets.dart';
import 'record_model.dart';

/// 让同一份仓储贯穿列表、详情和确认。新账号或新资源使用独立的页面键，
/// 旧页释放时清理待重试正文；从后台返回只重新读取当前可见页。
class RecordScreen<T extends Object, M extends RecordModel<T>>
    extends StatefulWidget {
  final String title;
  final M Function() create;
  final List<Widget> Function(BuildContext, M, T) content;
  const RecordScreen(this.title, this.create, this.content,
      {required super.key});
  @override
  State<RecordScreen<T, M>> createState() => _ScreenState<T, M>();
}

class _ScreenState<T extends Object, M extends RecordModel<T>>
    extends State<RecordScreen<T, M>> with WidgetsBindingObserver {
  late final M model = widget.create();
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    model.load();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed &&
        ModalRoute.of(context)?.isCurrent == true) {
      model.load(resume: true);
    }
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (context, _) {
        final data = model.data;
        return PopScope(
            canPop: !model.busy || !model.retryable,
            child: Scaffold(
                appBar: AppBar(title: Text(widget.title), actions: [
                  if (!model.finished)
                    IconButton(
                        tooltip: '刷新${widget.title}',
                        onPressed: model.ready ? model.load : null,
                        icon: const Icon(Icons.refresh))
                ]),
                body: !model.active
                    ? const Center(child: Text('登录已变化，请重新打开页面'))
                    : MatterBody(key: ObjectKey(data), [
                        if (data == null && model.busy)
                          const LinearProgressIndicator(),
                        if (data == null && model.error != null)
                          MatterError(model.error!, retry: model.load),
                        if (data != null) ...[
                          if (model.notice != null)
                            Padding(
                                padding: const EdgeInsets.only(bottom: 12),
                                child: Text(model.notice!,
                                    style: const TextStyle(
                                        color: PhoneColors.green))),
                          if (model.error != null && !model.retryable)
                            MatterError(model.error!),
                          ...widget.content(context, model, data),
                        ]
                      ])));
      });
}

/// 复选框只授权屏幕上这一份内容。外层文本输入与下拉选择在修改时
/// 取消勾选；结果未知时锁定输入并仅允许以原请求再查一次写入结果。
class ConfirmWrite extends StatelessWidget {
  final RecordModel model;
  final String scope, label;
  final bool checked;
  final ValueChanged<bool> change;
  final VoidCallback submit;
  final VoidCallback? cancel;
  const ConfirmWrite(this.model,
      {required this.scope,
      required this.label,
      required this.checked,
      required this.change,
      required this.submit,
      this.cancel,
      super.key});
  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        if (model.busy) const LinearProgressIndicator(),
        if (model.error != null) MatterError(model.error!),
        if (model.retryable) ...[
          const Text('结果尚未确定，请按原请求重试，或稍后重新打开核对。'),
          FilledButton(
              onPressed: model.busy ? null : model.retry,
              child: const Text('按原请求重试')),
        ] else ...[
          CheckboxListTile(
              value: checked,
              contentPadding: EdgeInsets.zero,
              controlAffinity: ListTileControlAffinity.leading,
              title: Text(scope),
              onChanged: model.ready ? (v) => change(v == true) : null),
          Wrap(
              alignment: WrapAlignment.end,
              spacing: 8,
              runSpacing: 6,
              children: [
                if (cancel != null)
                  TextButton(
                      onPressed: model.ready ? cancel : null,
                      child: const Text('取消填写')),
                FilledButton(
                    onPressed: model.ready && checked ? submit : null,
                    child: Text(label)),
              ])
        ]
      ]);
}

Widget recordLine(String label, String value) => Padding(
    padding: const EdgeInsets.only(bottom: 10),
    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(label,
          style: const TextStyle(fontSize: 13, color: PhoneColors.secondary)),
      const SizedBox(height: 3),
      Text(value)
    ]));
