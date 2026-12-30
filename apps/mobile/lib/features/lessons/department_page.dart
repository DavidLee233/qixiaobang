// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../actions/action_repository.dart' show memberNumber;
import '../matters/matter_widgets.dart';
import 'lesson_models.dart';
import 'lesson_repository.dart';
import 'record_widgets.dart';

class DepartmentPage extends StatelessWidget {
  final LessonRepository repository;
  const DepartmentPage(this.repository, {super.key});
  @override
  Widget build(BuildContext context) =>
      RecordScreen<List<Member>, DepartmentModel>(
          '部门授权',
          () => DepartmentModel(repository),
          (c, m, items) => [
                if (m.selected case final row?)
                  _Assign(m, row, key: ValueKey(row))
                else
                  _Members(m, items)
              ],
          key: ObjectKey(repository));
}

class _Members extends StatefulWidget {
  final DepartmentModel model;
  final List<Member> items;
  const _Members(this.model, this.items);
  @override
  State<_Members> createState() => _MembersState();
}

class _MembersState extends State<_Members> {
  String query = '';
  @override
  Widget build(BuildContext context) {
    final m = widget.model;
    final rows = widget.items.where((row) =>
        memberNumber(row.id).contains(query) ||
        (row.department.isEmpty ? '未分配' : row.department).contains(query));
    return MatterSection('成员与部门', [
      const Text('按成员编号核对身份。部门名精确匹配，未分配成员只能在经验库查看全企业经验。'),
      const SizedBox(height: 16),
      TextField(
          decoration: const InputDecoration(
              labelText: '查找成员编号或部门', prefixIcon: Icon(Icons.search)),
          onChanged: (v) => setState(() => query = v.trim())),
      const SizedBox(height: 12),
      if (rows.isEmpty) const Text('暂无匹配成员'),
      for (final row in rows)
        ListTile(
            contentPadding: EdgeInsets.zero,
            title: Text(
                '${memberNumber(row.id)}${row.id == m.repository.userId ? '（本人）' : ''}'),
            subtitle: Text(row.department.isEmpty ? '未分配' : row.department),
            trailing: const Icon(Icons.edit_outlined),
            onTap: m.ready ? () => m.edit(row) : null),
    ]);
  }
}

class _Assign extends StatefulWidget {
  final DepartmentModel model;
  final Member row;
  const _Assign(this.model, this.row, {super.key});
  @override
  State<_Assign> createState() => _AssignState();
}

class _AssignState extends State<_Assign> {
  late String name = widget.row.department;
  bool checked = false;
  @override
  Widget build(BuildContext context) {
    final m = widget.model;
    final code = memberNumber(widget.row.id);
    return MatterSection('调整部门 · $code', [
      Text(
          '当前部门：${widget.row.department.isEmpty ? '未分配' : widget.row.department}'),
      const Text('变更将影响该成员可见的部门经验。可输入新名称；清空输入框可解除分配。'),
      const SizedBox(height: 18),
      TextFormField(
          initialValue: widget.row.department,
          enabled: m.ready,
          maxLength: 40,
          decoration: const InputDecoration(labelText: '部门名称'),
          onChanged: (v) => setState(() {
                name = v;
                checked = false;
              })),
      ConfirmWrite(m,
          scope: name.isEmpty ? '确认解除 $code 的部门分配' : '确认将 $code 分配至「$name」',
          label: '确认变更',
          checked: checked,
          change: (v) => setState(() => checked = v),
          cancel: () => m.edit(null),
          submit: () => m.assign(name, confirmed: checked))
    ]);
  }
}
