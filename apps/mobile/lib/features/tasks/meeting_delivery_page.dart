// ignore_for_file: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:share_plus/share_plus.dart';
import '../../core/desktop.dart';
import '../../core/desktop_save.dart';
import '../../core/web_download.dart';

import 'meeting_delivery_model.dart';
import 'meeting_delivery_repository.dart';

class MeetingDeliveryPage extends StatefulWidget {
  final MeetingDeliveryRepository repository;
  const MeetingDeliveryPage({super.key, required this.repository});
  @override
  State<MeetingDeliveryPage> createState() => _MeetingDeliveryPageState();
}

class _MeetingDeliveryPageState extends State<MeetingDeliveryPage>
    with WidgetsBindingObserver {
  late final model = MeetingDeliveryModel(widget.repository);
  int days = 7;
  bool delivering = false;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    model.load();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed) model.clearPrivatePreview();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  Future<bool> confirm(String title, String text) async =>
      await showDialog<bool>(
          context: context,
          builder: (c) =>
              AlertDialog(title: Text(title), content: Text(text), actions: [
                TextButton(
                    onPressed: () => Navigator.pop(c, false),
                    child: const Text('取消')),
                FilledButton(
                    onPressed: () => Navigator.pop(c, true),
                    child: const Text('确认')),
              ])) ??
      false;

  Future<void> exportPdf(BuildContext buttonContext) async {
    if (delivering || !model.canPdf) return;
    final box = buttonContext.findRenderObject() as RenderBox?;
    final origin =
        box == null ? null : box.localToGlobal(Offset.zero) & box.size;
    final generationPreview = model.preview;
    final allowed = await confirm(
        '导出 PDF 副本', '只导出当前预览内容。保存或交给其他应用后的副本无法通过撤销链接收回，请核对内容后确认。');
    if (!mounted) return;
    if (!model.active) {
      // 对话框停留期间身份可能变化；清掉已绘制的旧预览并立即刷新禁用状态。
      model.clearPrivatePreview();
      return;
    }
    if (!allowed || !identical(generationPreview, model.preview)) {
      return;
    }
    setState(() => delivering = true);
    try {
      final value = await model.pdf(confirmed: true);
      if (!mounted ||
          !model.active ||
          value == null ||
          !identical(generationPreview, model.preview)) {
        return;
      }
      bool active() =>
          mounted &&
          model.active &&
          identical(generationPreview, model.preview) &&
          ModalRoute.of(context)?.isCurrent == true;
      if (kIsWeb) {
        final result = await const WebDownload().deliver('meeting.pdf', value,
            active: active, mimeType: 'application/pdf', shareTitle: '会议纪要');
        if (mounted && active()) {
          ScaffoldMessenger.of(context)
              .showSnackBar(SnackBar(content: Text(result.message)));
        }
        return;
      }
      if (nativeDesktop) {
        await saveDesktopCopy('meeting.pdf', value, active: active);
        return;
      }
      await SharePlus.instance.share(ShareParams(files: [
        XFile.fromData(value, mimeType: 'application/pdf', name: 'meeting.pdf')
      ], fileNameOverrides: [
        'meeting.pdf'
      ], title: '会议纪要', sharePositionOrigin: origin));
    } catch (_) {
      if (mounted && model.active) {
        ScaffoldMessenger.of(context)
            .showSnackBar(const SnackBar(content: Text('系统保存或分享未完成，请重试。')));
      }
    } finally {
      if (mounted) setState(() => delivering = false);
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
      animation: model,
      builder: (context, _) {
        final preview = model.preview, document = preview?['document'];
        return Scaffold(
            appBar: AppBar(title: const Text('会议分享与 PDF')),
            body: ListView(padding: const EdgeInsets.all(20), children: [
              const Text('匿名链接持有者无需登录即可查看所选内容。原音、私人背景和账务不包含在内；内容由 AI 生成，请先核对。'),
              SwitchListTile(
                  title: const Text('包含逐字稿'),
                  value: model.includeTranscript,
                  onChanged: model.active && !model.busy && !delivering
                      ? model.selectTranscript
                      : null),
              OutlinedButton(
                  onPressed: model.active && !model.busy && !delivering
                      ? model.load
                      : null,
                  child: const Text('重新预览')),
              if (!model.active) const Text('会话已变化，请返回会议列表重新打开。'),
              if (model.busy) const LinearProgressIndicator(),
              if (model.error != null)
                Text(model.error!,
                    style:
                        TextStyle(color: Theme.of(context).colorScheme.error)),
              if (document is Map) ...[
                const SizedBox(height: 16),
                Text(document['title'] as String,
                    style: Theme.of(context).textTheme.headlineSmall),
                for (final section in document['sections'] as List) ...[
                  const SizedBox(height: 16),
                  Text('${section['heading']}',
                      style: Theme.of(context).textTheme.titleMedium),
                  SelectableText('${section['body']}'),
                ],
                const SizedBox(height: 16),
                Text('行动项', style: Theme.of(context).textTheme.titleMedium),
                for (final action in document['action_items'] as List)
                  SelectableText(
                      '${action['action']}\n负责人：${action['owner'] ?? '待确认'}；截止日期：${action['due_at'] ?? '待确认'}'),
                if ((document['transcript'] as List).isNotEmpty) ...[
                  const SizedBox(height: 16),
                  Text('逐字稿', style: Theme.of(context).textTheme.titleMedium),
                  for (final segment in document['transcript'] as List)
                    SelectableText(
                        '[${segment['start_ms']}–${segment['end_ms']} ms] ${segment['speaker_label'] ?? '说话人未标注'}\n${segment['content']}'),
                ],
              ],
              const SizedBox(height: 20),
              DropdownButtonFormField<int>(
                  initialValue: days,
                  decoration: const InputDecoration(labelText: '匿名链接有效期'),
                  items: [
                    for (final value in [1, 7, 30])
                      DropdownMenuItem(value: value, child: Text('$value 天'))
                  ],
                  onChanged: model.busy || delivering
                      ? null
                      : (value) {
                          if (value != null) setState(() => days = value);
                        }),
              FilledButton(
                  onPressed: model.canPublish && !delivering
                      ? () async {
                          final shown = model.preview;
                          final accepted = await confirm('公开这份会议',
                              '确认后生成 $days 天有效的匿名链接。任何持有链接的人均可查看当前预览；请勿包含不希望公开的信息。');
                          if (mounted &&
                              accepted &&
                              identical(shown, model.preview)) {
                            await model.publish(days, confirmed: true);
                          }
                        }
                      : null,
                  child: const Text('确认生成匿名分享链接')),
              if (model.link != null) ...[
                SelectableText(model.link!),
                TextButton(
                    onPressed: () async {
                      final value = model.link;
                      if (value != null && model.active) {
                        await Clipboard.setData(ClipboardData(text: value));
                      }
                    },
                    child: const Text('复制分享链接')),
              ],
              if (model.publicationAttempted)
                const Text('公开链接只在本次成功回执中显示。后续可在“我的 → 我的分享”核对和撤销；本页不会再次创建。'),
              OutlinedButton(
                  onPressed: model.canRevoke && !delivering
                      ? () async {
                          if (await confirm(
                              '撤销会议分享', '旧链接将无法继续读取，已保存的副本无法收回。')) {
                            await model.revoke(confirmed: true);
                          }
                        }
                      : null,
                  child: const Text('撤销本次分享')),
              Builder(
                  builder: (buttonContext) => OutlinedButton.icon(
                      onPressed: model.canPdf && !delivering
                          ? () => exportPdf(buttonContext)
                          : null,
                      icon: const Icon(Icons.picture_as_pdf_outlined),
                      label: const Text('保存或分享 PDF'))),
              const Text(kIsWeb
                  ? '浏览器无法分享 PDF 时将尝试下载。链接撤销或到期后，导出的副本仍可能保留。'
                  : 'PDF 使用系统保存/分享菜单，不代表已送达他人。链接撤销或到期后，已导出的副本仍可能保留。'),
            ]));
      });
}
