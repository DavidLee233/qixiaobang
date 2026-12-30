import 'dart:convert';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';

const _path = '/knowledge-documents';

/// 运用统一的 Repository 和 ResourceModel；只根据服务端回执刷新，不乐观修改列表。
class KnowledgePage extends StatefulWidget {
  final Repository repository;
  final bool canManageCompany;
  const KnowledgePage(
      {super.key, required this.repository, required this.canManageCompany});

  @override
  State<KnowledgePage> createState() => _KnowledgeState();
}

class _KnowledgeState extends State<KnowledgePage> {
  late final model = ResourceModel(widget.repository, _path);

  Future<void> editor([Json? document]) async {
    final token = widget.repository.api.token;
    final endpoint = widget.repository.api.dio.options.baseUrl;
    try {
      final detail = document == null
          ? null
          : await widget.repository.get('$_path/${document['id']}') as Json;
      if (!mounted ||
          token != widget.repository.api.token ||
          endpoint != widget.repository.api.dio.options.baseUrl) {
        return;
      }
      final changed = await Navigator.push<bool>(
          context,
          MaterialPageRoute(
              builder: (_) => _MaterialEditor(
                    document: detail,
                    canManageCompany: widget.canManageCompany,
                    submit: (body) async {
                      if (token != widget.repository.api.token ||
                          endpoint !=
                              widget.repository.api.dio.options.baseUrl) {
                        throw ApiFailure('登录状态已变更，请返回后重试');
                      }
                      await model.mutate(
                          detail == null ? 'POST' : 'PATCH',
                          detail == null ? _path : '$_path/${detail['id']}',
                          body);
                    },
                    canEdit: detail == null ||
                        (detail['status'] == 'active' &&
                            (detail['scope'] == 'private' ||
                                widget.canManageCompany)),
                  )));
      if (mounted && changed == true) await model.load();
    } catch (error) {
      if (mounted) await inform(context, '$error');
    }
  }

  Future<void> changeState(Json row, {required bool delete}) async {
    final title = delete ? '删除材料' : '停用材料';
    final token = widget.repository.api.token;
    final endpoint = widget.repository.api.dio.options.baseUrl;
    if (!await confirm(
        context, title, '确认$title「${row['title']}」？关联的资料摘录和回答将无法再查看。')) {
      return;
    }
    if (!mounted ||
        token != widget.repository.api.token ||
        endpoint != widget.repository.api.dio.options.baseUrl) {
      return;
    }
    try {
      final uri = '$_path/${row['id']}';
      if (delete) {
        await model.mutate('DELETE', '$uri?version=${row['version']}', {});
      } else {
        await model
            .mutate('POST', '$uri/deactivate', {'version': row['version']});
      }
      if (mounted) await model.load();
    } catch (error) {
      if (mounted) await inform(context, '$error');
    }
  }

  @override
  Widget build(BuildContext context) => DataPage(
        title: '知识库',
        model: model,
        actions: [
          IconButton(
              onPressed: editor, tooltip: '添加材料', icon: const Icon(Icons.add))
        ],
        content: (_, m) =>
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          const Text('添加可用于决策分析的文本。保存时仅写入企小帮，不会自动发给模型。'),
          if (rows(m.data).isEmpty)
            const Padding(padding: EdgeInsets.all(16), child: Text('还没有材料')),
          for (final row in rows(m.data))
            Card(
                child: ListTile(
              title: Text('${row['title']}'),
              subtitle: Text('${row['scope'] == 'company' ? '企业共享' : '仅本人'} · '
                  '${row['status'] == 'active' ? '使用中' : '已停用'} · 版本 ${row['version']}'),
              onTap: m.saving ? null : () => editor(row),
              trailing: row['scope'] == 'private' || widget.canManageCompany
                  ? PopupMenuButton<String>(
                      enabled: !m.saving,
                      itemBuilder: (_) => [
                        if (row['status'] == 'active')
                          const PopupMenuItem(
                              value: 'deactivate', child: Text('停用')),
                        const PopupMenuItem(value: 'delete', child: Text('删除')),
                      ],
                      onSelected: (value) =>
                          changeState(row, delete: value == 'delete'),
                    )
                  : null,
            )),
        ]),
      );
}

class _MaterialEditor extends StatefulWidget {
  final Json? document;
  final bool canEdit, canManageCompany;
  final Future<void> Function(Json) submit;
  const _MaterialEditor(
      {required this.document,
      required this.canEdit,
      required this.canManageCompany,
      required this.submit});

  @override
  State<_MaterialEditor> createState() => _MaterialEditorState();
}

class _MaterialEditorState extends State<_MaterialEditor> {
  late final title =
      TextEditingController(text: widget.document?['title'] as String?);
  late final content =
      TextEditingController(text: widget.document?['content'] as String?);
  late String scope = widget.document?['scope'] as String? ?? 'private';
  late String kind = widget.document?['kind'] as String? ?? 'txt';
  bool busy = false;
  String? error;

  @override
  void dispose() {
    title.dispose();
    content.dispose();
    super.dispose();
  }

  Future<void> save() async {
    if (busy) return;
    final name = title.text.trim(), body = content.text;
    if (name.isEmpty ||
        body.trim().isEmpty ||
        utf8.encode(body).length > 200 * 1024) {
      setState(() => error = '请填写标题和正文；正文不能超过 200 KiB。');
      return;
    }
    if (!await confirm(context, '确认保存材料',
        scope == 'company' ? '同企业成员可以查看和选择参考。请确认允许共享本材料。' : '保存为仅本人可见的材料。')) {
      return;
    }
    if (!mounted || busy) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await widget.submit({
        'title': name,
        'content': body,
        'kind': kind,
        'confirmed': true,
        if (widget.document == null)
          'scope': scope
        else
          'version': widget.document!['version'],
      });
      if (mounted) Navigator.pop(context, true);
    } catch (e) {
      if (mounted) {
        setState(() {
          busy = false;
          error = '$e';
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(widget.document == null ? '添加材料' : '材料详情')),
        body: ListView(padding: const EdgeInsets.all(20), children: [
          TextField(
              controller: title,
              readOnly: !widget.canEdit || busy,
              maxLength: 120,
              decoration: const InputDecoration(labelText: '标题')),
          if (widget.canEdit) ...[
            if (widget.document == null && widget.canManageCompany)
              DropdownButtonFormField<String>(
                initialValue: scope,
                decoration: const InputDecoration(labelText: '可见范围'),
                onChanged: busy
                    ? null
                    : (value) => setState(() => scope = value ?? 'private'),
                items: const [
                  DropdownMenuItem(value: 'private', child: Text('仅本人')),
                  DropdownMenuItem(value: 'company', child: Text('企业共享'))
                ],
              ),
            DropdownButtonFormField<String>(
              initialValue: kind,
              decoration: const InputDecoration(labelText: '格式'),
              onChanged: busy
                  ? null
                  : (value) => setState(() => kind = value ?? 'txt'),
              items: const [
                DropdownMenuItem(value: 'txt', child: Text('纯文本')),
                DropdownMenuItem(value: 'md', child: Text('Markdown'))
              ],
            ),
          ],
          TextField(
              controller: content,
              readOnly: !widget.canEdit || busy,
              minLines: 7,
              maxLines: 15,
              decoration: const InputDecoration(labelText: '正文')),
          if (error != null) Text(error!),
          if (widget.canEdit)
            FilledButton(
                onPressed: busy ? null : save,
                child: Text(busy ? '保存中…' : '保存材料')),
        ]),
      );
}
