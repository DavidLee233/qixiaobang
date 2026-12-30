// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'chat_run_model.dart';
import 'chat_sources.dart';

class ChatSourcesDialog extends StatefulWidget {
  final ChatRunModel model;
  final ConfirmedChatSources? initial;
  const ChatSourcesDialog({super.key, required this.model, this.initial});

  @override
  State<ChatSourcesDialog> createState() => _ChatSourcesDialogState();
}

class _ChatSourcesDialogState extends State<ChatSourcesDialog> {
  late final keywords =
      TextEditingController(text: widget.initial?.publicQuery);
  late bool readWeb = widget.initial?.readWeb ?? false;
  late ChatSourceDocument? document = widget.initial?.document;
  bool choosing = false, loading = false, fileError = false;
  int offset = 0;
  ChatSourceDocumentsPage? files;

  Future<void> _loadFiles(int nextOffset) async {
    if (loading || !widget.model.sourceSettings.document) return;
    setState(() {
      choosing = true;
      loading = true;
      fileError = false;
      offset = nextOffset;
      files = null;
    });
    ChatSourceDocumentsPage? result;
    try {
      result = await widget.model.loadSourceDocuments(nextOffset);
    } catch (_) {
      // 文件读取失败不显示服务器原始错误；可在当前登录中手动重读。
    }
    if (!mounted) return;
    setState(() {
      files = result;
      fileError = result == null;
      loading = false;
    });
  }

  @override
  void dispose() {
    keywords.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final settings = widget.model.sourceSettings;
    final query = settings.search ? keywords.text.trim() : '';
    final invalidQuery =
        settings.search && ConfirmedChatSources.invalidKeywords(keywords.text);
    final selectedDocument = settings.document ? document : null;
    final confirmed = ConfirmedChatSources.fromConfirmation(
      settings: settings,
      keywords: settings.search ? keywords.text : '',
      readWeb: settings.web && readWeb,
      document: selectedDocument,
    );
    return AlertDialog(
      title: const Text('添加外部资料'),
      scrollable: true,
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (!settings.available) const Text('当前会话无法使用外部资料。'),
          if (settings.search) ...[
            Text(
                '公开关键词会发给${settings.searchRecipient?.id ?? "博查"}。请只输入可公开的词语，勿填客户资料、个人信息或企业机密。关键词由你单独填写。'),
            TextField(
              controller: keywords,
              autocorrect: false,
              enableSuggestions: false,
              decoration: InputDecoration(
                labelText: '公开关键词',
                errorText:
                    invalidQuery ? '请输入最多 160 字的公开关键词，不含网址、邮箱或换行。' : null,
              ),
              onChanged: (value) => setState(() {
                if (value.trim().isEmpty) readWeb = false;
              }),
            ),
            if (settings.web)
              CheckboxListTile(
                contentPadding: EdgeInsets.zero,
                title: const Text('读取搜索命中的公开网页'),
                value: readWeb,
                onChanged: query.isEmpty || invalidQuery
                    ? null
                    : (value) => setState(() => readWeb = value ?? false),
              ),
          ],
          if (settings.document) ...[
            const SizedBox(height: 12),
            Text(
                '选中的 PDF 会交给 ${settings.documentRecipient?.id ?? "MinerU"} 解析。请选择一份允许交给外部服务处理的文件。'),
            if (selectedDocument != null) ...[
              Text('所选 PDF：${selectedDocument.name}'),
              TextButton(
                onPressed: () => setState(() => document = null),
                child: const Text('移除所选 PDF'),
              ),
            ],
            if (!choosing)
              TextButton(
                onPressed: () => _loadFiles(0),
                child:
                    Text(selectedDocument == null ? '从我的文件选择 PDF' : '更换 PDF'),
              ),
            if (choosing) ...[
              if (loading) const LinearProgressIndicator(),
              if (fileError) ...[
                const Text('暂时无法读取你的文件。'),
                TextButton(
                    onPressed: () => _loadFiles(offset),
                    child: const Text('重试读取文件')),
              ],
              if (files case final page?) ...[
                if (page.documents.isEmpty) const Text('这一页没有已就绪的 PDF 文档。'),
                for (final file in page.documents)
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    title: Text(file.name),
                    selected: file.id == selectedDocument?.id,
                    onTap: () => setState(() {
                      document = file;
                      choosing = false;
                      files = null;
                    }),
                  ),
                Wrap(children: [
                  if (offset > 0)
                    TextButton(
                      onPressed: () =>
                          _loadFiles(offset - ChatRunModel.documentPageSize),
                      child: const Text('上一页'),
                    ),
                  if (page.hasNext)
                    TextButton(
                      onPressed: () =>
                          _loadFiles(offset + ChatRunModel.documentPageSize),
                      child: const Text('下一页'),
                    ),
                ]),
              ],
            ],
          ],
          if (settings.available) ...[
            const SizedBox(height: 12),
            const Text('发送问题后才会处理这些资料，取到的摘录会交给当前决策模型。'),
          ],
        ],
      ),
      actions: [
        TextButton(
            onPressed: () => Navigator.pop(context), child: const Text('取消')),
        if (settings.available)
          FilledButton(
            onPressed: confirmed == null
                ? null
                : () {
                    if (widget.model.canSend &&
                        widget.model.sourceSettings.allows(confirmed)) {
                      Navigator.pop(context, confirmed);
                    }
                  },
            child: const Text('确认添加'),
          ),
      ],
    );
  }
}
