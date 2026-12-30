// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../../core/phone_ui.dart';

class PhoneMeetingBanner extends StatelessWidget {
  final VoidCallback record, recordLong;
  const PhoneMeetingBanner({
    super.key,
    required this.record,
    required this.recordLong,
  });

  @override
  Widget build(BuildContext context) => PhoneBanner(
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text('会议音频与纪要',
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.titleLarge?.copyWith(
                    color: Colors.white,
                    fontWeight: FontWeight.w600,
                  )),
          const SizedBox(height: 12),
          FilledButton.icon(
            style: FilledButton.styleFrom(
              backgroundColor: const Color(0xffead5a9),
              foregroundColor: PhoneColors.ink,
            ),
            onPressed: record,
            icon: const Icon(Icons.mic_none, size: 21),
            label: const Text('录制会议音频', textAlign: TextAlign.center),
          ),
          const SizedBox(height: 4),
          TextButton.icon(
            style:
                TextButton.styleFrom(foregroundColor: const Color(0xfff1dfb8)),
            onPressed: recordLong,
            icon: const Icon(Icons.layers_outlined, size: 19),
            label: const Text('长会议与后台分段录音', textAlign: TextAlign.center),
          ),
        ]),
      );
}

class PhoneTaskFilters extends StatelessWidget {
  final String count, status;
  final Map<String, String> filters;
  final ValueChanged<String> select;
  final VoidCallback create;

  const PhoneTaskFilters({
    super.key,
    required this.count,
    required this.status,
    required this.filters,
    required this.select,
    required this.create,
  });

  @override
  Widget build(BuildContext context) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          PhoneHeading(count),
          const SizedBox(height: 12),
          LayoutBuilder(builder: (context, constraints) {
            final width = constraints.maxWidth;
            // 常规字号每行三项。更大文字降为两列，最后再降为单列。
            final requiredWidth =
                MediaQuery.textScalerOf(context).scale(14) * 3 + 28;
            final columns = width >= requiredWidth * 3 + 16
                ? 3
                : width >= requiredWidth * 2 + 8
                    ? 2
                    : 1;
            return Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final entry in filters.entries)
                  SizedBox(
                    width: (width - (columns - 1) * 8) / columns,
                    child: PhoneFilter(entry.value,
                        selected: status == entry.key,
                        onTap: () => select(entry.key)),
                  ),
              ],
            );
          }),
          const SizedBox(height: 16),
          FilledButton.icon(
            onPressed: create,
            icon: const Icon(Icons.add_rounded, size: 20),
            label: const Text('创建任务'),
          ),
          const SizedBox(height: 16),
        ],
      );
}

/// 列表仅接收可展示字段，正文和分章检查点仍由原任务详情按完成条件决定。
class PhoneTaskRow extends StatelessWidget {
  final String title, statusLabel;
  final String? reason, progress;
  final PhoneTone tone;
  final VoidCallback open;

  const PhoneTaskRow({
    super.key,
    required this.title,
    required this.statusLabel,
    required this.tone,
    this.reason,
    this.progress,
    required this.open,
  });

  @override
  Widget build(BuildContext context) {
    final text = Theme.of(context).textTheme;
    final badge = PhoneBadge(statusLabel, tone);
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Card(
        child: InkWell(
          onTap: open,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 15),
            child: LayoutBuilder(builder: (context, constraints) {
              final stacked = MediaQuery.textScalerOf(context).scale(15) * 14 >
                  constraints.maxWidth;
              return Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(children: [
                      Expanded(child: Text(title, style: text.titleMedium)),
                      if (!stacked) ...[const SizedBox(width: 8), badge],
                      const SizedBox(width: 6),
                      const Icon(Icons.chevron_right_rounded,
                          size: 19, color: PhoneColors.secondary),
                    ]),
                    if (stacked) ...[const SizedBox(height: 6), badge],
                    if (reason != null && reason!.trim().isNotEmpty) ...[
                      const SizedBox(height: 5),
                      Text(reason!,
                          style: text.bodySmall?.copyWith(fontSize: 13)),
                    ],
                    if (progress != null) ...[
                      const SizedBox(height: 10),
                      const Divider(),
                      const SizedBox(height: 9),
                      Text(progress!,
                          style: text.bodySmall?.copyWith(
                            color: PhoneColors.link,
                            fontSize: 13,
                          )),
                    ],
                  ]);
            }),
          ),
        ),
      ),
    );
  }
}
