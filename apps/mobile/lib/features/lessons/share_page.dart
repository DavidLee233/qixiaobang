// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../actions/review_form.dart' show ReviewGrid;
import '../matters/matter_widgets.dart';
import 'lesson_models.dart';
import 'lesson_repository.dart';
import 'record_widgets.dart';

class SharePage extends StatelessWidget {
  final LessonRepository repository;
  final ShareOrigin origin;
  const SharePage(this.repository, this.origin, {super.key});
  @override
  Widget build(BuildContext context) => RecordScreen<ShareState, ShareModel>(
      '申请共享经验',
      () => ShareModel(repository, origin),
      (c, m, state) => [
            if (state.receipt case final item?)
              MatterSection(item.title, [
                Text('${item.scope} · ${item.state}'),
                Text('有效至 ${item.validUntil}（北京时间，含当天）'),
                const Text('可在「企业经验库 → 我提交的」查看审核结果。'),
                TextButton(
                    onPressed: () => Navigator.pop(c),
                    child: const Text('返回复盘'))
              ])
            else
              _ShareForm(m),
          ],
      key: ValueKey((repository, origin)));
}

class _ShareForm extends StatefulWidget {
  final ShareModel model;
  const _ShareForm(this.model);
  @override
  State<_ShareForm> createState() => _ShareFormState();
}

class _ShareFormState extends State<_ShareForm> {
  String? department;
  String title = '', lesson = '', conditions = '';
  bool checked = false;
  Widget _input(String label, ValueChanged<String> update,
          {int limit = 1000}) =>
      TextField(
          enabled: widget.model.ready,
          maxLength: limit,
          maxLines: limit == 100 ? 1 : 6,
          minLines: limit == 100 ? 1 : 3,
          decoration:
              InputDecoration(labelText: label, alignLabelWithHint: true),
          onChanged: (v) {
            update(v);
            if (checked) setState(() => checked = false);
          });

  @override
  Widget build(BuildContext context) {
    final m = widget.model;
    return MatterSection('另写一份可共享的经验', [
      const Text('仅提交本页手填的脱敏版。请移除客户、成员、内部金额等敏感信息。原复盘、行动凭证和个人记忆不会随申请公开。'),
      const SizedBox(height: 12),
      Text('沿用复盘 v${m.origin.version} 的有效期，至 ${m.origin.until}（北京时间，含当天）。'),
      const SizedBox(height: 20),
      _input('共享标题', (v) => title = v, limit: 100),
      const SizedBox(height: 8),
      ReviewGrid([
        _input('脱敏经验', (v) => lesson = v),
        _input('适用条件（共享版）', (v) => conditions = v)
      ]),
      const SizedBox(height: 10),
      DropdownButtonFormField<String>(
          isExpanded: true,
          itemHeight: null,
          decoration: const InputDecoration(labelText: '共享范围'),
          items: [
            const DropdownMenuItem(value: '', child: Text('全企业')),
            for (final name in m.data!.departments)
              DropdownMenuItem(value: name, child: Text('部门 · $name')),
          ],
          onChanged: m.ready
              ? (v) => setState(() {
                    department = v;
                    checked = false;
                  })
              : null),
      const SizedBox(height: 10),
      const Text('由本企业另一位管理员审核。相同来源、相同范围只能有一条待审或已发布经验。'),
      ConfirmWrite(m,
          label: '提交共享申请',
          checked: checked,
          scope: department == null
              ? '请先选择共享范围'
              : '确认内容已脱敏，审核通过后向${department!.isEmpty ? '全企业' : '部门「$department」'}共享。',
          change: (v) => setState(() => checked = department != null && v),
          submit: () => m.submit(
              title: title,
              lesson: lesson,
              conditions: conditions,
              department: department,
              confirmed: checked)),
    ]);
  }
}
