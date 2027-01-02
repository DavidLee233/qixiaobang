// ignore_for_file: deprecated_member_use
import 'dart:convert';

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:share_plus/share_plus.dart';

import '../../core/resource.dart';
import '../../core/widgets.dart';
import '../../core/web_download.dart';
import 'meeting_lifecycle_model.dart';
import 'meeting_lifecycle_repository.dart';
import 'meeting_memory_page.dart';
import 'meeting_delivery_page.dart';
import 'meeting_delivery_repository.dart';

/// Embedded in meeting details; existing retry/cancel/usage controls stay owned
/// by their original task flow. Export is private text, never a public URL.
class MeetingLifecycleActions extends StatefulWidget {
  final Repository repository;
  final String meetingId;
  final Future<void> Function() onChanged;
  final VoidCallback onDeleted;
  const MeetingLifecycleActions(
      {super.key,
      required this.repository,
      required this.meetingId,
      required this.onChanged,
      required this.onDeleted});

  @override
  State<MeetingLifecycleActions> createState() =>
      _MeetingLifecycleActionsState();
}

class _MeetingLifecycleActionsState extends State<MeetingLifecycleActions> {
  late final model = MeetingLifecycleModel(
      MeetingLifecycleRepository(widget.repository.api, widget.meetingId));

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

  Future<void> _rename() async {
    final ticket = model.ticket;
    if (ticket == null || !model.canRename) return;
    final name = await showDialog<String>(
        context: context,
        builder: (_) => _MeetingRenameDialog(title: model.title));
    if (!mounted || name == null) return;
    if (!model.matches(ticket)) {
      await inform(context, '会议、身份或服务器已变化，请刷新核对后重新编辑。');
      return;
    }
    if (await model.rename(name, expected: ticket) && mounted && model.active) {
      await widget.onChanged();
    }
  }

  Future<void> _delete() async {
    final ticket = model.ticket;
    if (ticket == null || !model.canDelete) return;
    if (!await confirm(context, '删除会议', '要删除“${model.title}”吗？此操作不能撤销。')) {
      return;
    }
    if (!mounted || !model.matches(ticket)) return;
    if (!await _confirmDeleteScope()) {
      return;
    }
    if (!mounted || !model.matches(ticket)) return;
    if (await model.delete(confirmed: true, expected: ticket) &&
        mounted &&
        model.active) {
      widget.onDeleted();
    }
  }

  Future<bool> _confirmDeleteScope() async =>
      await showDialog<bool>(
          context: context,
          builder: (dialogContext) => AlertDialog(
                  scrollable: true,
                  title: const Text('再次确认删除范围'),
                  content: const Text(
                      '将删除本会议及其引用原音，并清理转写和纪要；旧回听将失效，共享该原音的其他会议也会失效。已导出的副本无法撤回。账务结果未知的记录仍保留供管理员核对。'),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(dialogContext, false),
                        child: const Text('取消')),
                    FilledButton(
                        onPressed: () => Navigator.pop(dialogContext, true),
                        child: const Text('确认删除'))
                  ])) ??
      false;

  Future<void> _preview() async {
    if (!await model.loadExport() || !mounted || !model.active) return;
    try {
      await Navigator.push<void>(
          context,
          MaterialPageRoute(
              builder: (_) => MeetingLifecycleExportPage(model: model)));
    } finally {
      if (mounted) model.clearPreview();
    }
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (context, _) =>
          Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            const Divider(),
            const Text('会议资料管理'),
            if (model.busy) const LinearProgressIndicator(),
            if (!model.active) const Text('身份或服务器已变化，请返回会议列表重新打开。'),
            if (model.error != null)
              Text(model.error!,
                  style: TextStyle(color: Theme.of(context).colorScheme.error)),
            TextButton.icon(
                onPressed: model.active && !model.busy && !model.deleted
                    ? model.load
                    : null,
                icon: const Icon(Icons.refresh),
                label: const Text('刷新核对会议')),
            TextButton.icon(
                onPressed: model.canRename ? _rename : null,
                icon: const Icon(Icons.edit_outlined),
                label: const Text('更改会议名称')),
            if (!model.requiresRefresh &&
                ({'queued', 'running', 'unknown'}.contains(model.status) ||
                    model.task?['execution_status'] == 'unknown'))
              const Text('待执行、执行中或结果未知时不能更名，请先核对任务状态。'),
            TextButton.icon(
                onPressed: model.canExport ? _preview : null,
                icon: const Icon(Icons.description_outlined),
                label: const Text('预览导出会议')),
            const Text('仅已完成且来源仍有效的会议可导出。不调用外部服务、不收费。'),
            TextButton.icon(
                onPressed: model.canExport
                    ? () => Navigator.push<void>(
                        context,
                        MaterialPageRoute(
                            builder: (_) => MeetingDeliveryPage(
                                repository: MeetingDeliveryRepository(
                                    widget.repository.api, widget.meetingId))))
                    : null,
                icon: const Icon(Icons.ios_share),
                label: const Text('匿名分享与 PDF 导出')),
            TextButton.icon(
                onPressed: model.canExport
                    ? () async {
                        await Navigator.push<void>(
                            context,
                            MaterialPageRoute(
                                builder: (_) => MeetingMemoryPage(
                                    repository: widget.repository,
                                    meetingId: widget.meetingId)));
                        if (mounted && model.active) await model.load();
                      }
                    : null,
                icon: const Icon(Icons.psychology_outlined),
                label: const Text('授权提取会议记忆候选')),
            TextButton.icon(
                onPressed: model.canDelete ? _delete : null,
                icon: const Icon(Icons.delete_outline),
                label: const Text('删除会议及原音')),
          ]));
}

class _MeetingRenameDialog extends StatefulWidget {
  final String title;
  const _MeetingRenameDialog({required this.title});
  @override
  State<_MeetingRenameDialog> createState() => _MeetingRenameDialogState();
}

class _MeetingRenameDialogState extends State<_MeetingRenameDialog> {
  late final controller = TextEditingController(text: widget.title);
  @override
  void dispose() {
    controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
          scrollable: true,
          title: const Text('更改会议名称'),
          content: TextField(
              controller: controller,
              maxLength: 100,
              decoration: const InputDecoration(labelText: '会议名称')),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('取消')),
            FilledButton(
                onPressed: () => Navigator.pop(context, controller.text),
                child: const Text('保存名称'))
          ]);
}

class MeetingLifecycleExportPage extends StatefulWidget {
  final MeetingLifecycleModel model;
  const MeetingLifecycleExportPage({super.key, required this.model});

  @override
  State<MeetingLifecycleExportPage> createState() =>
      _MeetingLifecycleExportPageState();
}

class _MeetingLifecycleExportPageState extends State<MeetingLifecycleExportPage>
    with WidgetsBindingObserver {
  MeetingLifecycleModel get model => widget.model;
  bool delivering = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // A private preview must not survive a background/login transition. A fresh
    // explicitly requested export is required before the next copy/share.
    if (state != AppLifecycleState.resumed) model.clearPreview();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  Future<void> _deliver(BuildContext buttonContext,
      {required bool share}) async {
    final shown = model.preview;
    if (delivering || shown == null || !model.active) return;
    setState(() => delivering = true);
    try {
      // Recheck current source authorization after the person's explicit click.
      // If content changed, display the new preview and require another click.
      if (!await model.loadExport() || !mounted || !model.active) return;
      if (model.preview != shown) {
        await inform(context, '会议导出内容已变化，请重新核对预览后再复制或分享。');
        return;
      }
      if (share) {
        if (kIsWeb) {
          // 服务端已核对 meeting.txt 和 UTF-8 内容。按文件交付，避免纯
          // 文本分享在不支持 Web Share 时将私有正文放进 mailto 地址。
          bool active() =>
              mounted &&
              model.active &&
              model.preview == shown &&
              ModalRoute.of(context)?.isCurrent == true;
          final result = await const WebDownload().deliver(
              'meeting.txt', utf8.encode(shown),
              active: active, mimeType: 'text/plain', shareTitle: '会议导出');
          if (mounted && active()) await inform(context, result.message);
          return;
        }
        if (!buttonContext.mounted) return;
        final box = buttonContext.findRenderObject() as RenderBox?;
        final result = await SharePlus.instance.share(ShareParams(
            text: shown,
            title: '会议导出 meeting.txt',
            sharePositionOrigin: box == null
                ? null
                : box.localToGlobal(Offset.zero) & box.size));
        if (mounted && model.active) {
          await inform(
              context,
              result.status == ShareResultStatus.dismissed
                  ? '已取消系统分享'
                  : '系统分享流程已返回；未验证收件人是否收到');
        }
      } else {
        await Clipboard.setData(ClipboardData(text: shown));
        if (mounted && model.active) await inform(context, '会议文本已复制');
      }
    } catch (_) {
      if (mounted && model.active) {
        await inform(context, '系统复制或分享未完成，请核对后再操作。');
      }
    } finally {
      if (mounted) setState(() => delivering = false);
    }
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (context, _) => Scaffold(
          appBar: AppBar(title: const Text('会议导出预览')),
          body: ListView(padding: const EdgeInsets.all(20), children: [
            const Text('请核对是否包含不希望对外提供的内容。复制或系统分享后，已导出的副本无法撤回；不会自动发送。'),
            if (kIsWeb) const Text('浏览器无法分享文件时将尝试下载 meeting.txt。'),
            if (model.busy) const LinearProgressIndicator(),
            if (model.error != null) Text(model.error!),
            if (model.preview != null)
              SelectableText(model.preview!)
            else
              const Text('预览已失效，请重新读取或返回会议详情。'),
            TextButton(
                onPressed:
                    model.canExport && !delivering ? model.loadExport : null,
                child: const Text('重新读取导出预览')),
            TextButton.icon(
                onPressed: model.preview != null && !model.busy && !delivering
                    ? () => _deliver(context, share: false)
                    : null,
                icon: const Icon(Icons.copy),
                label: const Text('复制会议文本')),
            Builder(
                builder: (buttonContext) => FilledButton.icon(
                    onPressed:
                        model.preview != null && !model.busy && !delivering
                            ? () => _deliver(buttonContext, share: true)
                            : null,
                    icon: const Icon(Icons.share_outlined),
                    label: const Text('本人确认并打开系统分享'))),
          ])));
}
