// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/app_theme.dart';
import 'matter_card.dart';
import 'matter_model.dart';
import 'matter_repository.dart';

String localTime(DateTime value) => value.toLocal().toString().substring(0, 16);
String readError(Object? e) => e is ApiFailure ? e.message : '读取失败，请重新加载';

class MatterSourceLabel extends StatelessWidget {
  final MatterSource source;
  final MatterModel model;
  const MatterSourceLabel(this.source, this.model, {super.key});

  @override
  Widget build(BuildContext context) {
    final title = model.sourceTitles[source];
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(
          '${sourceKinds[source.kind]} · v${source.version}　${title ?? shortActor(source.id)}'),
      if (title == null && source.kind != 'message') ...[
        if (model.titleError(source) case final message?) MatterError(message),
        TextButton(
          onPressed: model.loadingTitle(source)
              ? null
              : () => model.checkTitle(source),
          child: Text(model.loadingTitle(source) ? '正在核对…' : '查看标题'),
        ),
      ],
    ]);
  }
}

class MatterBody extends StatelessWidget {
  final List<Widget> children;
  const MatterBody(this.children, {super.key});

  @override
  Widget build(BuildContext context) => SafeArea(
        child: Align(
          alignment: Alignment.topCenter,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 1040),
            child: SingleChildScrollView(
              keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
              padding: EdgeInsets.all(
                  MediaQuery.sizeOf(context).width < 600 ? 14 : 24),
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: children),
            ),
          ),
        ),
      );
}

class MatterSection extends StatelessWidget {
  final String title;
  final List<Widget> children;
  final Widget? action;
  const MatterSection(this.title, this.children, {super.key, this.action});

  @override
  Widget build(BuildContext context) => Card(
        color: Colors.white,
        margin: const EdgeInsets.only(bottom: 14),
        shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
            side: const BorderSide(color: PhoneColors.line)),
        child: Padding(
          padding: const EdgeInsets.all(16),
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Row(children: [
              Expanded(
                  child: Text(title,
                      style: Theme.of(context)
                          .textTheme
                          .titleMedium
                          ?.copyWith(fontWeight: FontWeight.w600))),
              if (action != null) action!,
            ]),
            const SizedBox(height: 10),
            ...children,
          ]),
        ),
      );
}

class MatterHeading extends StatelessWidget {
  final MatterSummary item;
  final bool snapshot;
  const MatterHeading(this.item, {this.snapshot = false, super.key});

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(spacing: 10, runSpacing: 4, children: [
            Text(
                snapshot
                    ? '历史快照 · 只读'
                    : item.canDecide
                        ? '待我审批'
                        : item.owner
                            ? '我发起的'
                            : '我参与的',
                style: const TextStyle(
                    color: PhoneColors.action, fontWeight: FontWeight.w600)),
            Text('${matterStates[item.status] ?? '未知状态'} · v${item.version}'),
          ]),
          const SizedBox(height: 6),
          Text(item.title, style: Theme.of(context).textTheme.titleLarge),
          const SizedBox(height: 4),
          Text('更新于 ${localTime(item.updated)}',
              style: Theme.of(context).textTheme.bodySmall),
        ],
      );
}

class MatterError extends StatelessWidget {
  final String message;
  final VoidCallback? retry;
  final String label;
  const MatterError(this.message, {this.retry, this.label = '重新加载', super.key});

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(message,
              style: TextStyle(color: Theme.of(context).colorScheme.error)),
          if (retry != null) TextButton(onPressed: retry, child: Text(label)),
        ],
      );
}
