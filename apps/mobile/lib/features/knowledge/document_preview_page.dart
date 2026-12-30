import 'dart:math' show min;

// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/resource.dart';
import 'document_import_model.dart';
import 'document_import_repository.dart';

/// 只有审阅完整段落并明确确认后才请求入库。外部识别授权不包含入库授权。
/// 标题、正文、凭据和确认意图不写草稿；身份变更清空页面内存和编辑控件。
class DocumentPreviewPage extends StatefulWidget {
  final Repository repository;
  final String fileId;
  final bool ocr;
  final DocumentPreviewKind? expectedKind;
  final String? longJobId, externalHost;
  const DocumentPreviewPage(
      {super.key,
      required this.repository,
      required this.fileId,
      this.expectedKind,
      this.longJobId,
      this.externalHost,
      this.ocr = false});
  @override
  State<DocumentPreviewPage> createState() => _PreviewState();
}

class _PreviewState extends State<DocumentPreviewPage> {
  late final model = DocumentImportModel(DocumentImportRepository(
      widget.repository, widget.fileId,
      ocr: widget.ocr,
      expectedKind: widget.expectedKind,
      longJobId: widget.longJobId,
      externalHost: widget.externalHost));
  String get ocrWarning => 'OCR 识别可能出错，请对照原文件逐页核对数字、人名和单位。'
      '仅支持最多${widget.longJobId == null ? 4 : 32}页中英印刷体，不保证手写和表格识别效果。'
      '确认将保存整份识别正文，不支持编辑、部分入库或截断。';
  final title = TextEditingController(text: '导入文档');
  final _scroll = ScrollController(keepScrollOffset: false);
  static const _pageSize = 20;
  int _sheetIndex = 0, _start = 0;
  String scope = 'private';
  bool confirming = false;

  @override
  void initState() {
    super.initState();
    model.addListener(changed);
    model.load();
  }

  void changed() {
    if (model.preview == null) {
      _sheetIndex = 0;
      _start = 0;
    }
    if (!model.active) {
      title.clear();
      scope = 'private';
    }
    if (mounted) setState(() {});
  }

  // 换表时重置表内分页。选项只引用当前有效预览，切换身份后的旧菜单
  // 不得继续展示表名，也不能改变新预览的页码。
  Widget _sheetSelector(DocumentImportPreview preview) {
    return DropdownButton<int>(
      isExpanded: true,
      value: _sheetIndex,
      items: [
        for (var i = 0; i < preview.sheets.length; i++)
          DropdownMenuItem(
            value: i,
            child: AnimatedBuilder(
              animation: model,
              builder: (_, __) => Text(
                  identical(model.preview, preview)
                      ? '工作表 ${i + 1} · ${preview.sheets[i].name}'
                      : '',
                  overflow: TextOverflow.ellipsis),
            ),
          ),
      ],
      onChanged: (index) {
        if (index == null || !identical(model.preview, preview)) return;
        setState(() {
          _sheetIndex = index;
          _start = 0;
        });
        _scroll.jumpTo(0);
      },
    );
  }

  // 仅切换已完整校验的内存记录。按逻辑行标明区间，避免用户把浏览范围
  // 当成入库范围。翻页不访问服务器，也不改变指纹、原始顺序或确认意图。
  Widget _tableNavigation(int total) {
    void jump(int? start) {
      if (start == null || start == _start || !model.active) return;
      setState(() => _start = start);
      _scroll.jumpTo(0);
    }

    return Wrap(
      alignment: WrapAlignment.center,
      crossAxisAlignment: WrapCrossAlignment.center,
      children: [
        IconButton(
          tooltip: '上一页',
          icon: const Icon(Icons.chevron_left),
          onPressed: _start > 0 ? () => jump(_start - _pageSize) : null,
        ),
        DropdownButton<int>(
          value: _start,
          onChanged: jump,
          items: [
            for (var i = 0; i < total; i += _pageSize)
              DropdownMenuItem(
                value: i,
                child: Text('逻辑行 ${i + 2}–${min(i + _pageSize, total) + 1}'),
              ),
          ],
        ),
        IconButton(
          tooltip: '下一页',
          icon: const Icon(Icons.chevron_right),
          onPressed: _start + _pageSize < total
              ? () => jump(_start + _pageSize)
              : null,
        ),
      ],
    );
  }

  @override
  void didUpdateWidget(covariant DocumentPreviewPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(widget.repository, oldWidget.repository) ||
        widget.fileId != oldWidget.fileId ||
        widget.expectedKind != oldWidget.expectedKind ||
        widget.longJobId != oldWidget.longJobId ||
        widget.externalHost != oldWidget.externalHost ||
        widget.ocr != oldWidget.ocr) {
      model.invalidate();
    }
  }

  Future<void> importDocument() async {
    if (confirming) return;
    final intent = model.prepare(title.text, scope);
    if (intent == null) return;
    final notice = switch (intent.preview.kind) {
      DocumentPreviewKind.workbook =>
        '将保存整本工作簿，共 ${intent.preview.sheets.length} 张工作表、${intent.preview.blocks.length} 条记录。'
            '切换工作表或翻页不会改变入库范围。请核对各表名称、记录数和末行。数值按底层存值入库。',
      DocumentPreviewKind.table =>
        '将保存全部 ${intent.preview.blocks.length} 条记录，每条记录为一行 JSON，表头作为字段名。',
      DocumentPreviewKind.document => '将保存本次预览的完整解析正文，不支持替换或只保存部分段落。',
    };
    setState(() => confirming = true);
    final accepted = await showDialog<bool>(
        context: context,
        builder: (dialogContext) => AnimatedBuilder(
            animation: model,
            builder: (_, __) => AlertDialog(
                  scrollable: true,
                  title: const Text('确认加入知识库'),
                  content: Text(model.active
                      ? '标题：${intent.title}\n范围：${intent.scope == 'company' ? '企业共享（仅企业管理员）' : '仅本人'}\n'
                          '$notice'
                          '${model.repository.externalHost == null ? '' : '\n外部识别结果来自 ${model.repository.externalHost}。本次入库不会重新发起识别。'}'
                          '${model.repository.ocr ? '\n$ocrWarning' : ''}'
                          '${intent.scope == 'company' ? '\n同企业成员可查看和选作参考，请确认允许共享。' : ''}'
                      : '身份或服务地址已变化，请返回后重新打开预览。'),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(dialogContext, false),
                        child: const Text('取消')),
                    FilledButton(
                        onPressed: model.canImport
                            ? () => Navigator.pop(dialogContext, true)
                            : null,
                        child: const Text('确认入库')),
                  ],
                )));
    if (!mounted) return;
    setState(() => confirming = false);
    await model.submit(intent, confirmed: accepted == true);
    if (mounted &&
        accepted == true &&
        intent.preview.tableRows != null &&
        _scroll.hasClients) {
      _scroll.jumpTo(0);
    }
  }

  @override
  void dispose() {
    model.removeListener(changed);
    model.dispose();
    _scroll.dispose();
    title.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final active = model.active;
    final preview = model.preview;
    final records = preview?.tableRows;
    final kind = widget.expectedKind ?? preview?.kind;
    final workbook = kind == DocumentPreviewKind.workbook;
    final table = kind == DocumentPreviewKind.table;
    final sheet = preview != null && preview.sheets.isNotEmpty
        ? preview.sheets[_sheetIndex]
        : null;
    final offset = sheet?.start ?? 0;
    final total = sheet?.length ?? records?.length ?? 0;
    final receipt = model.receipt;
    final locked = model.busy || confirming || model.attempt != null;
    return Scaffold(
      appBar: AppBar(
          title: Text(model.repository.ocr
              ? '扫描件 OCR 预览'
              : workbook
                  ? '工作簿预览'
                  : table
                      ? '表格预览'
                      : '文档预览')),
      body: ListView(
          controller: _scroll,
          padding: const EdgeInsets.all(20),
          children: [
            if (!active)
              Text(model.repository.expired
                  ? '识别草稿已过期，请返回任务页刷新。'
                  : '身份或服务地址已变化，此页面已失效。请返回后重新打开预览。')
            else ...[
              if (model.repository.ocr) ...[
                if (widget.longJobId == null)
                  const Text('服务器本地对 PDF 所有页图像进行 OCR 识别，不会发送第三方，'
                      '不自动加入知识库或记忆；超过4页整份拒绝，不只识别前4页。')
                else if (preview != null)
                  Text(model.repository.externalHost == null
                      ? '这是本地逐页识别的完整草稿。请在到期前核对并确认入库。'
                      : '外部识别结果来自 ${model.repository.externalHost}。请在到期前逐页核对，再确认是否入库。'),
                Text(ocrWarning),
              ] else if (workbook) ...[
                const Text('服务器本地解析 XLSX，不发送第三方，不自动 OCR 或入库。'
                    '数值读取底层存值，不保留显示格式。建议先将日期、百分比和带前导零的编号转为文本。'),
                if (sheet != null && records != null && preview != null) ...[
                  const SizedBox(height: 12),
                  Text(
                      '整本共 ${preview.sheets.length} 张工作表 · ${records.length} 条记录',
                      style: Theme.of(context).textTheme.titleMedium),
                  const Text('各表第 1 行为表头，数据从第 2 行开始。请逐表核对，确认后整本入库。'),
                  if (preview.sheets.length > 1) _sheetSelector(preview),
                  Text(
                      '${sheet.name} · ${sheet.length} 条记录 · ${records[offset].length} 列',
                      style: Theme.of(context).textTheme.titleSmall),
                ],
              ] else if (table) ...[
                const Text('服务器本地解析 CSV、TSV，不发送第三方，不自动 OCR 或入库。'),
                if (records != null) ...[
                  const SizedBox(height: 12),
                  Text('${records.length} 条记录 · ${records.first.length} 列',
                      style: Theme.of(context).textTheme.titleMedium),
                  const Text('逻辑行 1 是表头，数据从第 2 行开始。单元格内换行不另计行号。'
                      '入库正文为 JSON 行，可展开核对原文。'),
                ],
              ] else ...[
                const Text('仅在服务器本地解析 TXT、MD、DOCX、PDF，不发送第三方，不自动加入知识库或记忆。'
                    'DOCX 显示段落位置，不提供排版页码。'),
                const Text('PDF 仅提取文字，页码来自 PDF 实体页，不保留原排版或表格结构。'
                    '扫描页、无文字、加密、损坏或过大的 PDF 会被拒绝；不会自动转云解析或 OCR。'),
                // 异常服务返回 OCR 时仍明确风险，绝不作为普通文字无提示入库。
                if (preview?.parserVersion == documentOcrParser)
                  Text('收到未授权的 OCR 结果，不能确认入库。$ocrWarning'),
              ],
              const SizedBox(height: 16),
              if (model.busy) const LinearProgressIndicator(),
              if (model.error != null) Text(model.error!),
              if (model.canLoad && preview == null)
                TextButton(
                    onPressed: model.load,
                    child: Text(model.requiresPreview ? '重新预览' : '重试')),
              if (receipt != null) ...[
                const Text('已加入知识库'),
                SelectableText('回执 ID：${receipt['id']}'),
                Text('标题：${receipt['title']} · '
                    '${receipt['scope'] == 'company' ? '企业共享' : '仅本人'} · '
                    '版本 ${receipt['version']}'),
              ],
              if (preview != null && preview.blocks.isEmpty)
                const Text('未找到可展示的文字；图片、扫描件或嵌入对象需要另行解析。'),
              if (records != null && preview != null) ...[
                if (total > _pageSize) _tableNavigation(total),
                for (var i = offset + _start;
                    i < offset + min(_start + _pageSize, total);
                    i++)
                  _TableRecord(
                      key: ValueKey(i),
                      label: sheet == null
                          ? '逻辑行 ${i + 2}'
                          : '${sheet.name} · 第 ${i - offset + 2} 行',
                      fields: records[i],
                      locator: preview.blocks[i]['locator'] as String,
                      content: preview.blocks[i]['content'] as String),
                if (total > _pageSize) _tableNavigation(total),
              ] else
                for (final block in preview?.blocks ?? [])
                  Card(
                      child: Padding(
                          padding: const EdgeInsets.all(16),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text('${block['locator']}',
                                  style:
                                      Theme.of(context).textTheme.labelSmall),
                              const SizedBox(height: 8),
                              SelectableText('${block['content']}'),
                            ],
                          ))),
              if (preview != null && receipt == null) ...[
                if (!preview.importable)
                  Text(preview.limitMessage ??
                      '此预览缺少有效入库凭据或完整文字，仅可查看；请返回核对文件与服务版本。')
                else ...[
                  TextField(
                      key: const ValueKey('document-import-title'),
                      controller: title,
                      enabled: !locked,
                      maxLength: 120,
                      decoration: const InputDecoration(labelText: '入库标题')),
                  DropdownButtonFormField<String>(
                      key: const ValueKey('document-import-scope'),
                      initialValue: scope,
                      decoration: const InputDecoration(labelText: '可见范围'),
                      items: const [
                        DropdownMenuItem(value: 'private', child: Text('仅本人')),
                        DropdownMenuItem(value: 'company', child: Text('企业共享')),
                      ],
                      onChanged: locked
                          ? null
                          : (value) =>
                              setState(() => scope = value ?? 'private')),
                  const Text('默认仅本人；企业共享仅限企业管理员，服务器会验证权限。'),
                  FilledButton(
                      onPressed: model.canImport && !confirming
                          ? importDocument
                          : null,
                      child: Text(model.busy
                          ? '提交中…'
                          : model.attempt != null
                              ? '重试相同内容'
                              : '加入知识库')),
                ],
              ],
            ],
          ]),
    );
  }
}

/// 只在记录滚入视口时构建字段控件。空字符串单独标记，保留实际文本中的
/// 前导零、空白和换行。展开所见即服务端的原始 JSON，便于区分空值与文字。
class _TableRecord extends StatelessWidget {
  final Map<String, String> fields;
  final String label, locator, content;

  const _TableRecord({
    super.key,
    required this.fields,
    required this.label,
    required this.locator,
    required this.content,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Card(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Wrap(
              spacing: 12,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Text(label, style: theme.textTheme.titleSmall),
                Text(locator, style: theme.textTheme.labelSmall),
              ],
            ),
            const Divider(),
            for (final field in fields.entries)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 4),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                        flex: 2,
                        child:
                            Text(field.key, style: theme.textTheme.labelLarge)),
                    const SizedBox(width: 12),
                    Expanded(
                        flex: 3,
                        child: field.value.isEmpty
                            ? Text('（空值）', style: theme.textTheme.bodySmall)
                            : SelectableText(field.value)),
                  ],
                ),
              ),
            ExpansionTile(
              tilePadding: EdgeInsets.zero,
              title: const Text('入库正文（JSON 行）'),
              expandedCrossAxisAlignment: CrossAxisAlignment.stretch,
              children: [SelectableText(content)],
            ),
          ],
        ),
      ),
    );
  }
}
