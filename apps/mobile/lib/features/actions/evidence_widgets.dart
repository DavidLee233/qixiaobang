import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/desktop.dart';
import '../../core/desktop_save.dart';
import '../../core/resource.dart';
import '../../core/web_download_button.dart';
import '../matters/matter_widgets.dart';
import 'action_evidence.dart';
import 'action_repository.dart';

/// 使用文件中心的原始分页，不按筛选后的文档数判断是否还有下一页。
/// 即使整页只有头像或音频，也能继续翻页。关闭选择框即释放列表。
class EvidencePicker extends StatefulWidget {
  final ActionRepository repository;
  const EvidencePicker(this.repository, {super.key});

  @override
  State<EvidencePicker> createState() => _EvidencePickerState();
}

class _EvidencePickerState extends State<EvidencePicker> {
  late final files = widget.repository.fileList()
    ..load(filter: {'kind': 'ready'});

  @override
  void dispose() {
    files.dispose();
    super.dispose();
  }

  Widget _documents() {
    if (!widget.repository.active) {
      return const Center(child: Text('登录已变化，请重新打开行动中心'));
    }
    if (files.loading) return const Center(child: CircularProgressIndicator());
    if (files.error != null) {
      return SingleChildScrollView(
          child: MatterError(readError(files.error), retry: files.load));
    }
    final items =
        rows(files.data).map(EvidenceDocument.fromFile).nonNulls.toList();
    if (items.isEmpty) {
      return Center(child: Text(files.hasNext ? '本页暂无可选文档，请翻页查看' : '本页暂无可选文档'));
    }
    return ListView(children: [
      for (final file in items)
        ListTile(
          contentPadding: EdgeInsets.zero,
          title: Text(file.name),
          subtitle: Text(evidenceSize(file.size)),
          onTap: () =>
              Navigator.pop(context, widget.repository.active ? file : null),
        ),
    ]);
  }

  @override
  Widget build(BuildContext context) => Dialog(
        insetPadding: const EdgeInsets.all(16),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 500, maxHeight: 560),
          child: Padding(
              padding: const EdgeInsets.all(16),
              child: ListenableBuilder(listenable: files, builder: _contents)),
        ),
      );

  Widget _contents(BuildContext context, Widget? child) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(children: [
            Expanded(
                child: Text('选择本人文档',
                    style: Theme.of(context).textTheme.titleLarge)),
            IconButton(
                tooltip: '关闭',
                icon: const Icon(Icons.close),
                onPressed: () => Navigator.pop(context)),
          ]),
          const Text('仅限已就绪的文档，最大 10 MiB。图片请按文档上传。'),
          Expanded(child: _documents()),
          if (widget.repository.active)
            Wrap(
                alignment: WrapAlignment.center,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  TextButton(
                      onPressed: !files.loading && files.hasPrevious
                          ? () => files.movePage(-1)
                          : null,
                      child: const Text('上一页')),
                  Text('第 ${files.currentPage} 页'),
                  TextButton(
                      onPressed: files.hasNext ? () => files.movePage(1) : null,
                      child: const Text('下一页')),
                ]),
        ],
      );
}

class EvidenceTile extends StatefulWidget {
  final ActionRepository repository;
  final String actionId;
  final EvidenceAttachment file;
  final VoidCallback sessionChanged;
  const EvidenceTile(
      this.repository, this.actionId, this.file, this.sessionChanged,
      {super.key});

  @override
  State<EvidenceTile> createState() => _EvidenceTileState();
}

class _EvidenceTileState extends State<EvidenceTile> {
  bool downloading = false;
  String? message;

  Future<void> _download() async {
    if (downloading) return;
    final file = widget.file;
    final service = widget.repository;
    bool active() =>
        mounted &&
        service.active &&
        widget.file == file &&
        widget.repository == service;
    setState(() {
      downloading = true;
      message = null;
    });
    try {
      final bytes = await service.download(widget.actionId, file);
      if (!active()) return;
      // 仅用户主动选择保存时交给系统。文件名不能决定路径，桌面在选址后再次核验会话。
      final name =
          file.name.replaceAll(RegExp(r'[\x00-\x1f/\\:*?"<>|]'), '_').trim();
      final suggested = {'', '.', '..'}.contains(name) ? '附件' : name;
      final saved = nativeDesktop
          ? await saveDesktopCopy(suggested, bytes, active: active)
          : await FilePicker.platform
                  .saveFile(fileName: suggested, bytes: bytes) !=
              null;
      if (saved && active()) message = '附件已保存';
    } catch (e) {
      message = e is ApiFailure ? e.message : '下载未完成，请检查网络和保存位置';
    } finally {
      if (mounted) {
        if (!service.active) widget.sessionChanged();
        setState(() => downloading = false);
      }
    }
  }

  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('附件　${widget.file.name} · ${evidenceSize(widget.file.size)}'),
        SelectableText('SHA-256　${widget.file.digest}',
            style: Theme.of(context).textTheme.bodySmall),
        if (kIsWeb)
          WebDownloadButton(
            widget.repository.evidenceDownload(widget.actionId, widget.file),
            key: ValueKey((widget.repository, widget.actionId, widget.file)),
            authorized: () => widget.repository.active,
          )
        else
          TextButton.icon(
            onPressed: downloading ? null : _download,
            icon: const Icon(Icons.download_outlined),
            label: Text(downloading ? '正在下载…' : '授权下载'),
          ),
        if (message case final text?) Text(text),
      ]);
}
