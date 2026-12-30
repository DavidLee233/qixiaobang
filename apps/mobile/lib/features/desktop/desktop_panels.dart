// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'desktop_model.dart';
import 'desktop_workspace.dart';

const deskInk = Color(0xff24272d);
const deskGold = Color(0xff89642c);
const deskLine = Color(0xffe7e5df);
const deskMuted = Color(0xff686c72);
const deskTint = Color(0xfff7f1e5);

extension DeskIcon on DeskKind {
  IconData get icon => switch (this) {
        DeskKind.conversation => Icons.chat_bubble_outline,
        DeskKind.meeting => Icons.mic_none,
        DeskKind.report => Icons.description_outlined,
        DeskKind.memory => Icons.psychology_outlined,
        DeskKind.document => Icons.library_books_outlined,
      };

  Color get color => switch (this) {
        DeskKind.meeting => const Color(0xff49698f),
        DeskKind.memory => const Color(0xff416e61),
        _ => deskGold,
      };

  Widget get badge => Container(
      width: 34,
      height: 34,
      decoration: BoxDecoration(
          color: color.withValues(alpha: .09),
          borderRadius: BorderRadius.circular(10)),
      child: Icon(icon, color: color, size: 19));
}

class DeskCard extends StatelessWidget {
  final String title;
  final List<Widget> children;
  final Widget? trailing;
  const DeskCard(this.title,
      {super.key, required this.children, this.trailing});

  @override
  Widget build(BuildContext context) => Material(
      color: Colors.white,
      shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16),
          side: const BorderSide(color: deskLine)),
      child: Padding(
          padding: const EdgeInsets.all(16),
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Padding(
                padding: const EdgeInsets.fromLTRB(4, 2, 4, 10),
                child: Row(children: [
                  Expanded(
                      child: Text(title,
                          style: const TextStyle(
                              color: deskInk,
                              fontWeight: FontWeight.w600,
                              fontSize: 16))),
                  if (trailing != null) trailing!,
                ])),
            ...children,
          ])));
}

/// 左栏与中窗资料面板共享同一份首页状态。自动读取只由工作区触发，
/// 失败、空结果和首次加载分开显示，重试与翻页均由用户触发。
class DesktopRecent extends StatelessWidget {
  final DesktopScope desk;
  final bool dark;
  final BuildContext? anchor;
  const DesktopRecent(
      {super.key, required this.desk, this.dark = false, this.anchor});

  @override
  Widget build(BuildContext context) {
    final history = desk.session.history;
    final color = dark ? const Color(0xffd4d5d8) : deskInk;
    final quiet = dark ? const Color(0xffb7b9bf) : deskMuted;
    return ListenableBuilder(
        listenable: history,
        builder: (context, _) {
          if (!desk.session.active) return const SizedBox.shrink();
          return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(children: [
                  Expanded(
                      child: Text('最近对话',
                          style: TextStyle(color: quiet, fontSize: 13))),
                  IconButton(
                      tooltip: '刷新最近对话',
                      color: quiet,
                      onPressed: history.busy ? null : history.load,
                      icon: const Icon(Icons.refresh, size: 17)),
                  IconButton(
                      tooltip: '全部对话',
                      color: quiet,
                      onPressed: () {
                        if (anchor != null) Navigator.pop(context);
                        desk.search(anchor ?? context,
                            kind: DeskKind.conversation);
                      },
                      icon: const Icon(Icons.history, size: 17)),
                ]),
                if (history.busy)
                  const LinearProgressIndicator(minHeight: 2)
                else if (history.error != null) ...[
                  Text(history.error!,
                      style: TextStyle(color: color, fontSize: 13)),
                  TextButton(
                      onPressed: history.load,
                      child: Text('重试', style: TextStyle(color: color))),
                ] else if (history.entries.isEmpty)
                  Text('还没有对话，可从决策页新建',
                      style: TextStyle(color: quiet, fontSize: 13)),
                for (final entry in history.entries.take(5))
                  Tooltip(
                      message: entry.title,
                      child: InkWell(
                        borderRadius: BorderRadius.circular(8),
                        onTap: () {
                          if (anchor != null) Navigator.pop(context);
                          desk.open(anchor ?? context, entry);
                        },
                        child: Padding(
                            padding: const EdgeInsets.symmetric(
                                horizontal: 6, vertical: 11),
                            child: Row(children: [
                              Icon(Icons.chat_outlined, size: 16, color: quiet),
                              const SizedBox(width: 10),
                              Expanded(
                                  child: Text(entry.title,
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                      style: TextStyle(
                                          fontSize: 14, color: color))),
                            ])),
                      )),
              ]);
        });
  }
}

/// 资料入口只按选择读取对应列表。不会提前拉取文件、企业档案或记忆，
/// 也不会把浏览资料的动作当作本次分析的授权。
class DesktopRail extends StatelessWidget {
  final DesktopScope desk;
  final BuildContext? anchor;
  final VoidCallback attachments, history, knowledge;
  const DesktopRail(
      {super.key,
      required this.desk,
      this.anchor,
      required this.attachments,
      required this.history,
      required this.knowledge});

  @override
  Widget build(BuildContext context) {
    void go(VoidCallback action) {
      if (!desk.session.active || !(anchor ?? context).mounted) return;
      if (anchor != null) Navigator.pop(context);
      action();
    }

    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      if (anchor != null) ...[
        DesktopRecent(desk: desk, anchor: anchor),
        const SizedBox(height: 16),
      ],
      DeskCard('参考资料', children: [
        for (final (kind, name) in const [
          (DeskKind.report, '经营报告'),
          (DeskKind.meeting, '会议纪要'),
          (DeskKind.memory, '个人记忆'),
          (DeskKind.document, '知识库材料'),
        ])
          ListTile(
              leading: kind.badge,
              title: Text(name, style: const TextStyle(fontSize: 15)),
              trailing:
                  const Icon(Icons.chevron_right, size: 18, color: deskMuted),
              contentPadding: const EdgeInsets.symmetric(horizontal: 4),
              onTap: () =>
                  go(() => desk.search(anchor ?? context, kind: kind))),
        const Divider(color: deskLine),
        const Text('仅供查阅。进入对话后可选择本次参考范围。',
            style: TextStyle(fontSize: 13, height: 1.6, color: deskMuted)),
      ]),
      const SizedBox(height: 16),
      DeskCard('快捷操作', children: [
        for (final action in [
          (Icons.history, '历史对话', history),
          (Icons.library_books_outlined, '知识库', knowledge),
          (Icons.folder_open_outlined, '文件与上传管理', attachments),
        ])
          ListTile(
              leading: Icon(action.$1, color: deskGold, size: 20),
              title: Text(action.$2, style: const TextStyle(fontSize: 15)),
              onTap: () => go(action.$3),
              contentPadding: const EdgeInsets.symmetric(horizontal: 6),
              trailing: const Icon(Icons.chevron_right, size: 18)),
      ]),
    ]);
  }
}
