// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../matters/matter_widgets.dart';
import 'lesson_models.dart';
import 'lesson_repository.dart';
import 'record_widgets.dart';
import 'department_page.dart';

class LibraryPage extends StatelessWidget {
  final LessonRepository repository;
  const LibraryPage(this.repository, {super.key});

  Future<void> _open(
      BuildContext context, LibraryModel model, Widget child) async {
    if (!model.check()) return;
    await Navigator.push(
        context, MaterialPageRoute<void>(builder: (_) => child));
    if (context.mounted) await model.load();
  }

  @override
  Widget build(BuildContext context) => RecordScreen<LessonBatch, LibraryModel>(
      '企业经验库',
      () => LibraryModel(repository),
      (c, m, batch) => [
            Wrap(
                spacing: 8,
                runSpacing: 6,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  for (final entry in m.views.entries)
                    ChoiceChip(
                        label: Text(entry.value),
                        selected: entry.key == m.view,
                        onSelected: m.ready
                            ? (_) => m.search(entry.key, m.query)
                            : null),
                  if (repository.admin)
                    TextButton.icon(
                        onPressed: m.ready
                            ? () => _open(c, m, DepartmentPage(repository))
                            : null,
                        icon: const Icon(Icons.groups_outlined),
                        label: const Text('部门授权')),
                ]),
            const SizedBox(height: 10),
            Text(switch (m.view) {
              'audit' => '管理全企业各部门的申请和发布记录。不能审核自己提交的经验。',
              'mine' => '在已确认且未过期的行动复盘中申请共享。驳回或撤销后可重新申请。',
              _ => '仅展示全企业和你所在部门的有效经验。复用只登记用途，不写入个人记忆。',
            }),
            const SizedBox(height: 16),
            _Search(m),
            const SizedBox(height: 16),
            if (batch.items.isEmpty) const MatterSection('暂无匹配的经验', []),
            LayoutBuilder(builder: (_, box) {
              final columns =
                  box.maxWidth >= MediaQuery.textScalerOf(c).scale(740) ? 2 : 1;
              return Wrap(spacing: 14, children: [
                for (final item in batch.items)
                  SizedBox(
                      width: (box.maxWidth - 14 * (columns - 1)) / columns,
                      child: Card(
                          color: Colors.white,
                          margin: const EdgeInsets.only(bottom: 12),
                          clipBehavior: Clip.antiAlias,
                          child: InkWell(
                              onTap: m.ready
                                  ? () => _open(
                                      c,
                                      m,
                                      LessonPage(repository, item.id,
                                          inLibrary: m.view == 'library'))
                                  : null,
                              child: Padding(
                                  padding: const EdgeInsets.all(16),
                                  child: Column(
                                      crossAxisAlignment:
                                          CrossAxisAlignment.start,
                                      children: [
                                        _Heading(item),
                                        const SizedBox(height: 8),
                                        Text(item.title,
                                            style: Theme.of(c)
                                                .textTheme
                                                .titleMedium,
                                            maxLines: 2,
                                            overflow: TextOverflow.ellipsis),
                                        const SizedBox(height: 6),
                                        Text(item.lesson,
                                            maxLines: 3,
                                            overflow: TextOverflow.ellipsis),
                                        const SizedBox(height: 10),
                                        Row(children: [
                                          Expanded(
                                              child: Text(
                                                  '有效至 ${item.validUntil}',
                                                  style: Theme.of(c)
                                                      .textTheme
                                                      .bodySmall)),
                                          const Icon(Icons.chevron_right)
                                        ]),
                                      ])))))
              ]);
            }),
            Wrap(
                alignment: WrapAlignment.center,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  TextButton(
                      onPressed: m.ready && batch.page > 1
                          ? () =>
                              m.search(m.view, m.query, number: batch.page - 1)
                          : null,
                      child: const Text('上一页')),
                  Text('第 ${batch.page} 页 · 共 ${batch.total} 条'),
                  TextButton(
                      onPressed: m.ready &&
                              batch.page * batch.size < batch.total
                          ? () =>
                              m.search(m.view, m.query, number: batch.page + 1)
                          : null,
                      child: const Text('下一页')),
                ]),
          ],
      key: ObjectKey(repository));
}

class _Search extends StatefulWidget {
  final LibraryModel model;
  const _Search(this.model);
  @override
  State<_Search> createState() => _SearchState();
}

class _SearchState extends State<_Search> {
  late final controller = TextEditingController(text: widget.model.query);
  @override
  void dispose() {
    controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final m = widget.model;
    void search() => m.search(m.view, controller.text);
    return TextField(
        controller: controller,
        enabled: m.ready,
        textInputAction: TextInputAction.search,
        onSubmitted: (_) => search(),
        decoration: InputDecoration(
            labelText: '搜索企业经验',
            suffixIcon: Row(mainAxisSize: MainAxisSize.min, children: [
              if (m.query.isNotEmpty)
                IconButton(
                    tooltip: '清空搜索',
                    onPressed: () => m.search(m.view, ''),
                    icon: const Icon(Icons.clear)),
              IconButton(
                  tooltip: '搜索经验',
                  onPressed: search,
                  icon: const Icon(Icons.search)),
            ])));
  }
}

class _Heading extends StatelessWidget {
  final Lesson item;
  const _Heading(this.item);
  @override
  Widget build(BuildContext context) =>
      Wrap(spacing: 12, runSpacing: 6, children: [
        Text(item.state,
            style: const TextStyle(
                color: PhoneColors.action, fontWeight: FontWeight.w600)),
        Text(item.scope),
        if (item.owner) const Text('我提交的'),
        Text('复用 ${item.reuseCount} 次'),
        if (item.reused)
          const Text('我已复用', style: TextStyle(color: PhoneColors.green)),
      ]);
}

class LessonPage extends StatelessWidget {
  final LessonRepository repository;
  final String id;
  final bool inLibrary;
  const LessonPage(this.repository, this.id,
      {required this.inLibrary, super.key});
  @override
  Widget build(BuildContext context) => RecordScreen<Lesson, LessonModel>(
      '经验详情',
      () => LessonModel(repository, id, inLibrary: inLibrary),
      (c, m, item) => [
            MatterSection(item.title, [
              _Heading(item),
              const SizedBox(height: 10),
              Text('有效至 ${item.validUntil}（北京时间，含当天） · v${item.version}'),
              const Divider(height: 26),
              recordLine('共享经验', item.lesson),
              recordLine('适用条件', item.conditions),
              if (item.note.isNotEmpty) recordLine('处理说明', item.note),
            ]),
            if (m.operation case final op?)
              _Operation(m, op, key: ValueKey(op))
            else
              Wrap(spacing: 10, runSpacing: 8, children: [
                for (final op in m.operations)
                  if (op == 'approve' || op == 'reuse')
                    FilledButton(
                        onPressed: m.ready ? () => m.edit(op) : null,
                        child: Text(lessonOps[op]!))
                  else
                    OutlinedButton(
                        onPressed: m.ready ? () => m.edit(op) : null,
                        child: Text(lessonOps[op]!)),
              ]),
          ],
      key: ValueKey((repository, id, inLibrary)));
}

class _Operation extends StatefulWidget {
  final LessonModel model;
  final String op;
  const _Operation(this.model, this.op, {super.key});
  @override
  State<_Operation> createState() => _OperationState();
}

class _OperationState extends State<_Operation> {
  bool checked = false;
  String note = '';
  @override
  Widget build(BuildContext context) {
    final m = widget.model, op = widget.op;
    return MatterSection(lessonOps[op]!, [
      TextField(
          enabled: m.ready,
          minLines: 2,
          maxLines: 5,
          maxLength: 500,
          decoration: InputDecoration(
              labelText: switch (op) {
            'reuse' => '复用用途',
            'revoke' => '撤销理由',
            _ => '审核理由'
          }),
          onChanged: (v) {
            note = v;
            if (checked) setState(() => checked = false);
          }),
      ConfirmWrite(m,
          scope: switch (op) {
            'approve' => '确认发布至${m.data!.scope}，有效期内范围内成员可查看并登记复用。',
            'reject' => '确认驳回本次申请，申请人可以重新提交。',
            'revoke' => '确认撤销共享，停止在经验库展示。',
            _ => '确认登记本次用途。每人仅可登记一次，不写入个人记忆。',
          },
          label: '确认${lessonOps[op]}',
          checked: checked,
          change: (v) => setState(() => checked = v),
          cancel: () => m.edit(null),
          submit: () => m.apply(note, confirmed: checked)),
    ]);
  }
}
