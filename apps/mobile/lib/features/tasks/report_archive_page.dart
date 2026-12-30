// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/widgets.dart';
import 'report_archive_model.dart';
import 'report_archive_repository.dart';
import 'report_delivery_page.dart';

class ReportArchivePage extends StatefulWidget {
  final ReportArchiveRepository repository;
  final bool previewCurrent;
  const ReportArchivePage(
      {super.key, required this.repository, this.previewCurrent = false});

  @override
  State<ReportArchivePage> createState() => _ReportArchivePageState();
}

class _ReportArchivePageState extends State<ReportArchivePage>
    with WidgetsBindingObserver {
  late final model = ReportArchiveModel(widget.repository);
  bool confirming = false, _showingDelivery = false;
  int _lifecycleGeneration = 0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    initialize();
  }

  Future<void> initialize() async {
    final generation = _lifecycleGeneration;
    await model.load();
    if (mounted &&
        !_showingDelivery &&
        generation == _lifecycleGeneration &&
        widget.previewCurrent) {
      await model.loadPreview();
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      if (!_showingDelivery) model.resume();
    } else {
      _lifecycleGeneration++;
      model.clearPrivateState();
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  Future<void> archive() async {
    if (confirming || !model.canArchive) return;
    final shown = model.preview;
    setState(() => confirming = true);
    try {
      final accepted = await confirm(context, '归档当前报告',
          '请核对上方整份成果及来源。确认归档报告版本 ${shown!.version} 的当前预览；归档后仍需原来源及授权有效才能查看、导出或分享。');
      if (!mounted) return;
      if (accepted && model.active && identical(shown, model.preview)) {
        await model.archive(confirmed: true);
      }
    } finally {
      if (mounted) setState(() => confirming = false);
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
      animation: model,
      builder: (context, _) {
        final listing = model.listing;
        final document = model.preview?.document;
        final enabled = model.canLoad && !confirming;
        return PopScope<void>(
            onPopInvokedWithResult: (didPop, _) {
              if (didPop) {
                _lifecycleGeneration++;
                model.clearPrivateState();
              }
            },
            child: Scaffold(
                appBar: AppBar(title: const Text('报告历史归档')),
                body: ListView(padding: const EdgeInsets.all(20), children: [
                  const Text('历史按归档时的报告版本展示。来源或授权失效后不可查看；不会自动改为最新版本。'),
                  if (!model.active) const Text('账号或服务地址已变化，请返回详情重新打开。'),
                  if (model.busy) const LinearProgressIndicator(),
                  if (model.error != null)
                    Text(model.error!,
                        style: TextStyle(
                            color: Theme.of(context).colorScheme.error)),
                  if (model.outcome != null) Text(model.outcome!),
                  OutlinedButton.icon(
                      onPressed: enabled ? () => model.load() : null,
                      icon: const Icon(Icons.refresh),
                      label: const Text('刷新历史核对')),
                  if (listing != null) ...[
                    Text('共 ${listing.total} 份归档 · 第 ${listing.page} 页'),
                    if (listing.items.isEmpty) const Text('暂无归档记录'),
                    for (final item in listing.items)
                      Card(
                          child: ListTile(
                              enabled: enabled && item.available,
                              title:
                                  Text(item.available ? item.title : '归档已失效'),
                              subtitle: Text('报告版本 ${item.version}'
                                  '${item.available ? '\n生成时间：${item.generatedAt}' : ''}\n归档时间：${item.archivedAt}'
                                  '${item.available ? '' : '\n原来源或授权已失效，无法查看正文。'}'),
                              trailing: Icon(item.available
                                  ? Icons.chevron_right
                                  : Icons.lock_outline),
                              onTap: !enabled || !item.available
                                  ? null
                                  : () async {
                                      final selected = model.select(item);
                                      if (selected == null) return;
                                      _showingDelivery = true;
                                      _lifecycleGeneration++;
                                      await Navigator.push(
                                          context,
                                          MaterialPageRoute<void>(
                                              builder: (_) =>
                                                  ReportDeliveryPage(
                                                      repository: selected,
                                                      archived: true)));
                                      if (mounted) {
                                        _showingDelivery = false;
                                        model.resume();
                                      }
                                    })),
                    Row(children: [
                      TextButton(
                          onPressed: enabled && listing.page > 1
                              ? () => model.load(page: listing.page - 1)
                              : null,
                          child: const Text('上一页')),
                      TextButton(
                          onPressed: enabled &&
                                  listing.page * listing.pageSize <
                                      listing.total
                              ? () => model.load(page: listing.page + 1)
                              : null,
                          child: const Text('下一页')),
                    ]),
                  ],
                  if (widget.repository.currentVersion != null) ...[
                    const Divider(),
                    Text('当前报告版本：${widget.repository.currentVersion}'),
                    const Text('仅可归档真实已完成且来源有效的整份成果。先预览并审阅，再显式确认。'),
                    OutlinedButton(
                        onPressed: model.canPreview && !confirming
                            ? model.loadPreview
                            : null,
                        child: const Text('预览当前报告以归档')),
                    if (document != null) ...[
                      Text(document['title'] as String,
                          style: Theme.of(context).textTheme.headlineSmall),
                      Text('报告版本：${document['report_version']}'),
                      Text('生成时间：${document['generated_at']}'),
                      for (final section in document['sections'] as List) ...[
                        const SizedBox(height: 16),
                        Text(section['heading'] as String,
                            style: Theme.of(context).textTheme.titleMedium),
                        SelectableText(section['body'] as String),
                        Text(
                            '依据编号：${(section['source_ids'] as List).join('、')}'),
                      ],
                      const SizedBox(height: 16),
                      const Text('来源版本'),
                      for (final source in document['sources'] as List)
                        Text(
                            '${source['source_id']} · ${source['label']} · 版本 ${source['version']}\n记录时间：${source['observed_at']}'),
                    ],
                    FilledButton.icon(
                        onPressed:
                            model.canArchive && !confirming ? archive : null,
                        icon: const Icon(Icons.archive_outlined),
                        label: const Text('确认归档当前报告')),
                  ],
                ])));
      });
}
