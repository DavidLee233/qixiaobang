// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../../core/phone_ui.dart';

class PhoneMemoryTools extends StatelessWidget {
  final TextEditingController search;
  final String category, total, active;
  final Map<String, String> categories;
  final ValueChanged<String> select;
  final VoidCallback submit, reset, add, candidates, settings;

  const PhoneMemoryTools({
    super.key,
    required this.search,
    required this.category,
    required this.categories,
    required this.total,
    required this.active,
    required this.select,
    required this.submit,
    required this.reset,
    required this.add,
    required this.candidates,
    required this.settings,
  });

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      const Text('管理长期记忆；对话可按次选择召回已确认且有效的记忆。'),
      const SizedBox(height: 4),
      Wrap(alignment: WrapAlignment.spaceBetween, children: [
        TextButton(onPressed: candidates, child: const Text('查看自动记忆候选')),
        TextButton(onPressed: settings, child: const Text('自动记忆记录方式')),
      ]),
      const SizedBox(height: 8),
      TextField(
        controller: search,
        textInputAction: TextInputAction.search,
        onSubmitted: (_) => submit(),
        decoration: InputDecoration(
          labelText: '搜索名称或内容',
          suffixIcon: IconButton(
            tooltip: '搜索',
            onPressed: submit,
            icon: const Icon(Icons.search),
          ),
        ),
      ),
      const SizedBox(height: 12),
      SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: Row(children: [
          for (final entry in categories.entries)
            Padding(
              padding: const EdgeInsets.only(right: 8),
              child: PhoneFilter(entry.value,
                  selected: category == entry.key,
                  onTap: () => select(entry.key)),
            ),
        ]),
      ),
      const SizedBox(height: 14),
      Wrap(alignment: WrapAlignment.spaceBetween, spacing: 12, children: [
        Text(total, style: text.bodySmall?.copyWith(fontSize: 13)),
        Text(active,
            style: text.bodySmall
                ?.copyWith(fontSize: 13, color: PhoneColors.green)),
      ]),
      const SizedBox(height: 6),
      Wrap(
        alignment: WrapAlignment.spaceBetween,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          TextButton(onPressed: reset, child: const Text('重置')),
          FilledButton.icon(
            onPressed: add,
            icon: const Icon(Icons.add_rounded, size: 20),
            label: const Text('新增记忆'),
          ),
        ],
      ),
      const SizedBox(height: 12),
    ]);
  }
}

class PhoneMemoryCard extends StatelessWidget {
  final String title, value, category;
  final String? status;
  final VoidCallback open, edit, toggle, remove;

  const PhoneMemoryCard({
    super.key,
    required this.title,
    required this.value,
    required this.category,
    required this.status,
    required this.open,
    required this.edit,
    required this.toggle,
    required this.remove,
  });

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Card(
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          InkWell(
            onTap: open,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 15, 12, 12),
              child: Row(children: [
                Expanded(
                    child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(title, style: text.titleMedium),
                    if (value.isNotEmpty) ...[
                      const SizedBox(height: 5),
                      Text(value,
                          maxLines: 3,
                          overflow: TextOverflow.ellipsis,
                          style: text.bodyMedium?.copyWith(
                            fontSize: 14,
                            color: PhoneColors.secondary,
                          )),
                    ],
                  ],
                )),
                const SizedBox(width: 6),
                const Icon(Icons.chevron_right_rounded,
                    size: 19, color: PhoneColors.secondary),
              ]),
            ),
          ),
          const Divider(indent: 16, endIndent: 16),
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 4, 8, 4),
            child: Wrap(
              alignment: WrapAlignment.spaceBetween,
              crossAxisAlignment: WrapCrossAlignment.center,
              spacing: 4,
              children: [
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 6),
                  child: Wrap(spacing: 6, runSpacing: 4, children: [
                    PhoneBadge(category, PhoneTone.neutral),
                    if (status == 'disabled')
                      const PhoneBadge('已停用', PhoneTone.attention),
                  ]),
                ),
                Wrap(children: [
                  TextButton(onPressed: edit, child: const Text('编辑')),
                  TextButton(
                      onPressed: toggle,
                      child: Text(status == 'active' ? '停用' : '激活')),
                  TextButton(
                    style: TextButton.styleFrom(
                        foregroundColor: PhoneColors.danger),
                    onPressed: remove,
                    child: const Text('删除'),
                  ),
                ]),
              ],
            ),
          ),
        ]),
      ),
    );
  }
}
