// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../../core/phone_ui.dart';
import '../dashboard/dashboard_entry.dart';

/// 入口只修改传入的草稿。新建、进入对话和语音返回都走 DecisionPage 的原操作。
class PhoneDecision extends StatelessWidget {
  final VoidCallback? metrics;
  final VoidCallback? dashboard;
  final TextEditingController input;
  final List<String> templates;
  final VoidCallback attachments,
      voice,
      history,
      knowledge,
      start,
      create,
      matters,
      actionCenter;

  const PhoneDecision({
    super.key,
    required this.input,
    required this.templates,
    required this.attachments,
    required this.voice,
    required this.history,
    required this.knowledge,
    required this.start,
    required this.create,
    required this.matters,
    required this.actionCenter,
    this.metrics,
    this.dashboard,
  });

  @override
  Widget build(BuildContext context) => PhoneSurface(
        child: LayoutBuilder(builder: (context, constraints) {
          final small = constraints.maxWidth < 360;
          final text = Theme.of(context).textTheme;
          final scaler = MediaQuery.textScalerOf(context);
          final compact = constraints.maxWidth < 190 + scaler.scale(18) * 7;
          final split = constraints.maxWidth < 184 + scaler.scale(18) * 6.5;
          final actions = [
            IconButton(
              tooltip: '知识库',
              icon: const Icon(Icons.library_books_outlined),
              onPressed: knowledge,
            ),
            if (compact)
              IconButton(
                tooltip: '历史',
                icon: const Icon(Icons.history),
                onPressed: history,
              )
            else
              TextButton(onPressed: history, child: const Text('历史')),
            IconButton(
              tooltip: '新对话',
              icon: const Icon(Icons.add_comment_outlined),
              onPressed: create,
            ),
            const SizedBox(width: 6),
          ];
          return Scaffold(
            appBar: AppBar(
              titleSpacing: small ? 14 : 20,
              title: const Text('企小帮 · 决策'),
              actions: split ? null : actions,
            ),
            body: ListView(
              padding:
                  EdgeInsets.fromLTRB(small ? 14 : 20, 10, small ? 14 : 20, 20),
              keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
              children: [
                if (split)
                  Row(
                      mainAxisAlignment: MainAxisAlignment.end,
                      children: actions),
                if (dashboard case final open?) DashboardEntry(open),
                PhoneBanner(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text('让经营问题，更清晰',
                          style: TextStyle(
                            color: Colors.white,
                            fontFamily: 'QxbSerif',
                            fontFamilyFallback: const ['QxbSans', 'sans-serif'],
                            fontWeight: FontWeight.w600,
                            fontSize: small ? 23 : 26,
                            letterSpacing: .3,
                            height: 1.42,
                          )),
                      const SizedBox(height: 14),
                      Text('结合企业资料，梳理问题与行动方向',
                          style: TextStyle(
                            fontSize: small ? 13 : 14,
                            height: 1.55,
                            color: const Color(0xffe7ce96),
                          )),
                    ],
                  ),
                ),
                const SizedBox(height: 20),
                Wrap(
                  alignment: WrapAlignment.spaceBetween,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    PhoneHeading(small ? '提问' : '从一个问题开始'),
                    for (final entry in {
                      '经营事项': matters,
                      '行动中心': actionCenter,
                      if (metrics != null) '经营指标': metrics!
                    }.entries)
                      TextButton(
                        style: TextButton.styleFrom(
                          minimumSize: const Size(48, 30),
                          padding: const EdgeInsets.symmetric(horizontal: 6),
                          tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                        ),
                        onPressed: entry.value,
                        child: Text(entry.key),
                      ),
                  ],
                ),
                const SizedBox(height: 10),
                ValueListenableBuilder<TextEditingValue>(
                  valueListenable: input,
                  builder: (_, draft, __) => Column(
                    children: [
                      for (final template in templates)
                        Padding(
                          padding: const EdgeInsets.only(bottom: 9),
                          child: _Question(
                            template: template,
                            selected: draft.text == template,
                            onTap: () => input.value = TextEditingValue(
                              text: template,
                              selection: TextSelection.collapsed(
                                  offset: template.length),
                            ),
                          ),
                        ),
                    ],
                  ),
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: input,
                  minLines: constraints.maxHeight < 650 ? 2 : 5,
                  maxLines: 5,
                  style: text.bodyLarge,
                  scrollPadding: const EdgeInsets.only(bottom: 76),
                  decoration: const InputDecoration(hintText: '描述你的经营问题…'),
                ),
                const SizedBox(height: 8),
                Wrap(
                  alignment: WrapAlignment.spaceBetween,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  runSpacing: 6,
                  children: [
                    Row(mainAxisSize: MainAxisSize.min, children: [
                      IconButton(
                        tooltip: '附件',
                        icon: const Icon(Icons.attach_file, size: 22),
                        onPressed: attachments,
                      ),
                      IconButton(
                        tooltip: '短语音输入',
                        icon: const Icon(Icons.mic_none, size: 23),
                        onPressed: voice,
                      ),
                    ]),
                    FilledButton.icon(
                      onPressed: start,
                      iconAlignment: IconAlignment.end,
                      icon: const Icon(Icons.arrow_forward_rounded, size: 18),
                      label: const Text('进入对话'),
                    ),
                  ],
                ),
                const SizedBox(height: 6),
                Text('模板仅填入输入框。发送后可手动刷新查看回答生成进度。', style: text.bodySmall),
              ],
            ),
          );
        }),
      );
}

class _Question extends StatelessWidget {
  final String template;
  final bool selected;
  final VoidCallback onTap;
  const _Question(
      {required this.template, required this.selected, required this.onTap});

  @override
  Widget build(BuildContext context) => Semantics(
        selected: selected,
        button: true,
        child: Card(
          color: selected ? const Color(0xfffffbf1) : null,
          shape: selected
              ? const RoundedRectangleBorder(
                  side: BorderSide(color: Color(0xffc09d61)),
                  borderRadius: BorderRadius.all(Radius.circular(14)),
                )
              : null,
          child: InkWell(
            onTap: onTap,
            child: ConstrainedBox(
              constraints: const BoxConstraints(minHeight: 56),
              child: Padding(
                padding:
                    const EdgeInsets.symmetric(horizontal: 15, vertical: 12),
                child: Row(children: [
                  Expanded(
                      child: Text(template,
                          style: Theme.of(context).textTheme.bodyLarge)),
                  const SizedBox(width: 8),
                  Icon(selected ? Icons.check_rounded : Icons.north_west,
                      size: 18, color: PhoneColors.gold),
                ]),
              ),
            ),
          ),
        ),
      );
}
