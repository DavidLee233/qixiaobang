// Flutter开发SDK的Material迁移提示；保持本项目现有稳定兼容入口。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:share_plus/share_plus.dart';

import '../../core/widgets.dart';
import '../../core/web_download.dart';
import '../../core/desktop.dart';
import '../../core/desktop_save.dart';
import 'report_delivery_model.dart';
import 'report_delivery_repository.dart';

class ReportDeliveryPage extends StatefulWidget {
  final ReportDeliveryRepository repository;
  final bool archived;
  const ReportDeliveryPage(
      {super.key, required this.repository, this.archived = false});
  @override
  State<ReportDeliveryPage> createState() => _ReportDeliveryPageState();
}

class _ReportDeliveryPageState extends State<ReportDeliveryPage>
    with WidgetsBindingObserver {
  late final model = ReportDeliveryModel(
      widget.archived && !widget.repository.archived
          ? widget.repository.asArchived()
          : widget.repository);
  int days = 7;
  bool confirming = false, delivering = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    model.load();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      model.resume();
    } else {
      model.clearPrivatePreview();
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    widget.repository.close();
    super.dispose();
  }

  /// 所有正文交付确认绑定同一不可变预览；后台清除或切换身份后失效。
  Future<void> withConfirmation(
      String title, String text, Future<void> Function() action,
      {bool requiresPreview = true}) async {
    if (confirming || delivering || !model.active || model.busy) return;
    final shown = model.preview;
    if (requiresPreview && shown == null) return;
    setState(() => confirming = true);
    try {
      final accepted = await confirm(context, title, text);
      if (!mounted) return;
      if (!model.active) {
        model.clearPrivatePreview();
        return;
      }
      if (accepted && (!requiresPreview || identical(shown, model.preview))) {
        await action();
      }
    } finally {
      if (mounted) setState(() => confirming = false);
    }
  }

  Future<void> exportFile(
      BuildContext buttonContext, ReportExportFormat format) async {
    final box = buttonContext.findRenderObject() as RenderBox?;
    final origin =
        box == null ? null : box.localToGlobal(Offset.zero) & box.size;
    await withConfirmation('导出 ${format.name.toUpperCase()} 副本',
        '只导出当前选定版本的预览内容。保存或交给其他应用后的副本无法通过撤销链接收回，请核对内容后确认。', () async {
      final shown = model.preview;
      setState(() => delivering = true);
      try {
        final bytes = await model.exportFile(format, confirmed: true);
        if (!mounted ||
            !model.active ||
            ModalRoute.of(context)?.isCurrent != true ||
            bytes == null ||
            !identical(shown, model.preview)) {
          return;
        }
        final name =
            'report-v${shown!.document['report_version']}.${format.name}';
        bool active() =>
            mounted &&
            model.active &&
            identical(shown, model.preview) &&
            ModalRoute.of(context)?.isCurrent == true;
        if (kIsWeb) {
          final result = await const WebDownload().deliver(name, bytes,
              active: active, mimeType: format.mimeType, shareTitle: '报告副本');
          if (mounted && active()) await inform(context, result.message);
          return;
        }
        if (nativeDesktop) {
          await saveDesktopCopy(name, bytes, active: active);
          return;
        }
        await SharePlus.instance.share(ShareParams(files: [
          XFile.fromData(bytes, mimeType: format.mimeType, name: name)
        ], fileNameOverrides: [
          name
        ], title: '报告副本', sharePositionOrigin: origin));
      } catch (_) {
        if (mounted && model.active) {
          await inform(context, '系统保存或分享未完成，请重试。');
        }
      } finally {
        if (mounted) setState(() => delivering = false);
      }
    });
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
      animation: model,
      builder: (context, _) {
        final preview = model.preview, document = preview?.document;
        final available = !confirming && !delivering;
        return PopScope<void>(
            onPopInvokedWithResult: (didPop, _) {
              if (didPop) model.clearPrivatePreview();
            },
            child: Scaffold(
                appBar: AppBar(
                    title: Text(
                        model.repository.archived ? '历史报告导出与分享' : '报告导出与分享')),
                body: ListView(padding: const EdgeInsets.all(20), children: [
                  Text('所选报告版本：${model.repository.version}'),
                  if (model.repository.archived)
                    const Text('正在查看所选归档版本，仍须复核原来源和授权；失效后不能交付，也不会自动切换到最新版。'),
                  const Text(
                      '内容由 AI 生成，请逐项核对。匿名链接持有者无需登录即可查看预览内容；不提供原始来源定位或原文。'),
                  OutlinedButton(
                      onPressed: model.canLoad && available ? model.load : null,
                      child: const Text('重新预览所选版本')),
                  if (!model.active) const Text('会话已变化，请返回报告详情重新打开。'),
                  if (model.busy) const LinearProgressIndicator(),
                  if (model.error != null)
                    Text(model.error!,
                        style: TextStyle(
                            color: Theme.of(context).colorScheme.error)),
                  if (document != null) ...[
                    const SizedBox(height: 16),
                    Text(document['title'] as String,
                        style: Theme.of(context).textTheme.headlineSmall),
                    Text('报告版本：${document['report_version']}'),
                    Text('生成时间：${document['generated_at']}'),
                    for (final section in document['sections'] as List) ...[
                      const SizedBox(height: 16),
                      Text(section['heading'] as String,
                          style: Theme.of(context).textTheme.titleMedium),
                      SelectableText(section['body'] as String),
                      Text('依据编号：${(section['source_ids'] as List).join('、')}'),
                    ],
                    const SizedBox(height: 16),
                    Text('来源版本',
                        style: Theme.of(context).textTheme.titleMedium),
                    for (final source in document['sources'] as List)
                      Text(
                          '${source['source_id']} · ${source['label']} · 版本 ${source['version']}\n记录时间：${source['observed_at']}'),
                  ],
                  const SizedBox(height: 20),
                  DropdownButtonFormField<int>(
                      initialValue: days,
                      decoration: const InputDecoration(labelText: '匿名链接有效期'),
                      items: [
                        for (final value in [1, 7, 30])
                          DropdownMenuItem(
                              value: value, child: Text('$value 天'))
                      ],
                      onChanged: model.active && !model.busy && available
                          ? (value) {
                              if (value != null) setState(() => days = value);
                            }
                          : null),
                  FilledButton(
                      onPressed: model.canPublish && available
                          ? () => withConfirmation(
                              '公开这份报告',
                              '确认后生成 $days 天有效的匿名链接。任何持有链接的人均可查看当前预览；请确认内容适合公开。',
                              () => model.publish(days, confirmed: true))
                          : null,
                      child: const Text('确认生成匿名分享链接')),
                  if (model.link != null) ...[
                    SelectableText(model.link!),
                    TextButton(
                        onPressed: available
                            ? () async {
                                final link = model.link;
                                if (link != null && model.active) {
                                  await Clipboard.setData(
                                      ClipboardData(text: link));
                                }
                              }
                            : null,
                        child: const Text('复制分享链接')),
                  ],
                  if (model.publicationAttempted)
                    const Text(
                        '本页只尝试发布一次。链接仅在成功回执中显示；请在“我的 → 我的分享”核对和撤销，丢失回执不会自动重新发布。'),
                  OutlinedButton(
                      onPressed: model.canRevoke && available
                          ? () => withConfirmation(
                              '撤销报告分享',
                              '旧链接将无法继续读取，已保存的副本无法收回。',
                              () => model.revoke(confirmed: true),
                              requiresPreview: false)
                          : null,
                      child: const Text('撤销本次分享')),
                  for (final format in ReportExportFormat.values)
                    Builder(
                        builder: (buttonContext) => OutlinedButton.icon(
                            onPressed: model.canExport && available
                                ? () => exportFile(buttonContext, format)
                                : null,
                            icon: Icon(format == ReportExportFormat.pdf
                                ? Icons.picture_as_pdf_outlined
                                : Icons.description_outlined),
                            label: Text('保存或分享 ${format.name.toUpperCase()}'))),
                  const Text(kIsWeb
                      ? '浏览器无法分享文件时将尝试下载。链接撤销或到期后，导出的副本仍可能保留。'
                      : '导出只打开系统保存或分享菜单，不代表对方已经收到。链接撤销或到期后，导出的副本仍可能保留。'),
                ])));
      });
}
