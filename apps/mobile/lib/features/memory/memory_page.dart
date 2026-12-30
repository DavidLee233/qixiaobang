// SDK 3.50 的迁移提示不影响标准 Material 兼容入口；保持官方 Flutter API。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/app_theme.dart';
import '../../core/phone_list_page.dart';
import '../../core/phone_ui.dart';
import 'phone_memory.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';
import '../account/workspace_pages.dart';
import '../actions/action_repository.dart';
import '../actions/review_page.dart';
import '../lessons/library_page.dart';
import '../lessons/lesson_repository.dart';
import 'candidate_page.dart';

const categories = [
  'user_profile',
  'user_preference',
  'business',
  'strategy',
  'knowledge',
];
const categoryLabels = {
  'user_profile': '用户画像',
  'user_preference': '用户偏好',
  'business': '业务信息',
  'strategy': '战略规划',
  'knowledge': '经验知识',
};

class MemoryPage extends StatefulWidget {
  final Repository repository;
  final bool admin;
  const MemoryPage({super.key, required this.repository, this.admin = false});
  @override
  State<MemoryPage> createState() => _MemoryState();
}

class _MemoryState extends State<MemoryPage> {
  final search = TextEditingController();
  String category = '';
  int page = 1;
  @override
  void dispose() {
    search.dispose();
    super.dispose();
  }

  Future<void> edit(BuildContext c, ResourceModel m, Json? row) async {
    await Navigator.push(
      c,
      MaterialPageRoute<bool>(
        builder: (_) => FieldsPage(
          title: row == null ? '新增记忆' : '编辑记忆',
          fields: const {'key': '记忆名称', 'value': '内容', 'category': '分类'},
          initial: row ?? {'category': categories.first},
          notice: '分类：${categories.join('、')}。修改时保留服务端版本用于冲突检测。',
          submit: (v) async {
            if (!categories.contains(v['category'])) {
              throw ApiFailure('请选择五种分类之一');
            }
            await m.mutate(
              row == null ? 'POST' : 'PUT',
              row == null ? m.path : '${m.path}/${row['id']}',
              {
                ...v,
                'status': row?['status'] ?? 'active',
                'valid_until': row?['valid_until'],
                if (row != null) 'version': row['version'],
              },
            );
          },
        ),
      ),
    );
    await m.load();
  }

  /// 分类、键盘搜索和搜索按钮使用同一组查询条件。换页仅在最近一次查询上改页码，
  /// 不把尚未提交的输入带到下一页，也不改变记忆接口原有的独立分页规则。
  void filter(ResourceModel m, String selected) {
    setState(() => category = selected);
    page = 1;
    m.load(filter: {'q': search.text, 'category': category, 'page': page});
  }

  void reset(ResourceModel m) {
    search.clear();
    setState(() => category = '');
    page = 1;
    m.load(filter: {});
  }

  void move(ResourceModel m, int delta) {
    page += delta;
    m.load(filter: {...m.query, 'page': page});
  }

  /// 以本页读取的版本提交更改，服务端处理冲突。成功后重读当前查询，
  /// 失败保留现有列表，既不假设修改成功，也不自动重试。
  Future<void> toggle(BuildContext c, ResourceModel m, Json row) async {
    try {
      await m.mutate('PUT', '${m.path}/${row['id']}', {
        'category': row['category'],
        'key': row['key'],
        'value': row['value'],
        'valid_until': row['valid_until'],
        'status': row['status'] == 'active' ? 'disabled' : 'active',
        'version': row['version'],
      });
      await m.load();
    } catch (e) {
      if (c.mounted) inform(c, '$e');
    }
  }

  Future<void> remove(BuildContext c, ResourceModel m, Json row) async {
    if (!await confirm(
      c,
      '删除记忆',
      '记忆将从后续召回中失效；来源对话不会由客户端删除。',
    )) {
      return;
    }
    try {
      await m.mutate(
        'DELETE',
        '${m.path}/${row['id']}?version=${row['version']}',
        {},
      );
      await m.load();
    } catch (e) {
      if (c.mounted) inform(c, '$e');
    }
  }

  void showMemory(BuildContext c, Json row) {
    // Repository.normalize 已展开 data，兼容直接投影及嵌套的手工来源。
    // 反查只传定位编号，既不复制记忆正文到复盘，也不以记忆状态代替授权。
    final source = row['source'];
    final reviewId =
        row['review_id'] ?? (source is Map ? source['review_id'] : null);
    final memoryId = row['id'];
    final service = ActionRepository(widget.repository);
    final linked =
        reviewId is String && reviewId.isNotEmpty && memoryId is String;
    showDialog<void>(
      context: c,
      builder: (dialog) => AlertDialog(
        title: const Text('记忆详情'),
        content: SingleChildScrollView(
            child: Details(linked
                ? {
                    '来源': '经营复盘',
                    for (final field in row.entries)
                      if (!{'review_id', 'source', 'id'}.contains(field.key))
                        field.key: field.value
                  }
                : row)),
        actions: [
          if (linked)
            TextButton(
                onPressed: () {
                  Navigator.pop(dialog);
                  if (!service.active) return;
                  Navigator.push(
                      c,
                      MaterialPageRoute<void>(
                          builder: (_) =>
                              ReviewPage.memory(service, reviewId, memoryId)));
                },
                child: const Text('查看原复盘')),
          TextButton(
            onPressed: () => Navigator.pop(dialog),
            child: const Text('关闭'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) => mainListPage(
        title: '记忆管理',
        model: ResourceModel(widget.repository, '/memories'),
        content: (c, m) {
          final records = rows(m.data);
          final library = OutlinedButton.icon(
              onPressed: () {
                final service =
                    LessonRepository(widget.repository, admin: widget.admin);
                Navigator.push(
                    c,
                    MaterialPageRoute<void>(
                        builder: (_) => LibraryPage(service)));
              },
              icon: const Icon(Icons.auto_stories_outlined),
              label: const Text('企业经验库'));
          final data = m.data;
          final count = data is Map ? data['total'] : null;
          final active = data is Map ? data['page_active_count'] : null;
          final totalLabel = '筛选总数：${count ?? '未提供'}';
          final activeLabel =
              '本页激活：${active ?? records.where((e) => e['status'] == 'active').length}';
          void candidates() => Navigator.push(
              c,
              MaterialPageRoute<void>(
                builder: (_) =>
                    MemoryCandidatePage(repository: widget.repository),
              ));
          void settings() => Navigator.push(
              c,
              MaterialPageRoute<void>(
                builder: (_) =>
                    IntelligenceSettingsPage(repository: widget.repository),
              ));
          final VoidCallback? previous = page <= 1 ? null : () => move(m, -1);
          final VoidCallback? next = records.isEmpty ? null : () => move(m, 1);
          if (phoneHost) {
            return Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  library,
                  PhoneMemoryTools(
                    search: search,
                    category: category,
                    categories: const {'': '全部', ...categoryLabels},
                    total: totalLabel,
                    active: activeLabel,
                    select: (value) => filter(m, value),
                    submit: () => filter(m, category),
                    reset: () => reset(m),
                    add: () => edit(c, m, null),
                    candidates: candidates,
                    settings: settings,
                  ),
                  if (records.isEmpty)
                    const PhoneEmpty(
                        Icons.psychology_outlined, '没有匹配的记忆，试试更换分类或新增'),
                  for (final row in records)
                    PhoneMemoryCard(
                      title: '${row['key'] ?? row['title'] ?? '记忆'}',
                      value: '${row['value'] ?? ''}',
                      category: categoryLabels[row['category']] ?? '未分类',
                      status: row['status']?.toString(),
                      open: () => showMemory(c, row),
                      edit: () => edit(c, m, row),
                      toggle: () => toggle(c, m, row),
                      remove: () => remove(c, m, row),
                    ),
                  PhonePager(page: page, previous: previous, next: next),
                ]);
          }
          return Column(children: [
            library,
            const Text('管理长期记忆；对话可按次选择召回已确认且有效的记忆。'),
            TextButton(onPressed: candidates, child: const Text('查看自动记忆候选')),
            TextButton(onPressed: settings, child: const Text('自动记忆记录方式')),
            TextField(
              controller: search,
              decoration: InputDecoration(
                labelText: '搜索名称或内容',
                suffixIcon: IconButton(
                  icon: const Icon(Icons.search),
                  onPressed: () => filter(m, category),
                ),
              ),
            ),
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(children: [
                for (final cat in ['', ...categories])
                  Padding(
                    padding: const EdgeInsets.all(4),
                    child: ChoiceChip(
                      label: Text(cat.isEmpty ? '全部' : categoryLabels[cat]!),
                      selected: category == cat,
                      onSelected: (_) => filter(m, cat),
                    ),
                  ),
              ]),
            ),
            Row(children: [
              Text(totalLabel),
              const Spacer(),
              Text(activeLabel)
            ]),
            Row(children: [
              TextButton(onPressed: () => reset(m), child: const Text('重置')),
              const Spacer(),
              FilledButton(
                  onPressed: () => edit(c, m, null), child: const Text('新增记忆')),
            ]),
            if (records.isEmpty)
              const Padding(
                padding: EdgeInsets.all(32),
                child: Text('没有匹配的记忆，试试更换分类或新增'),
              ),
            for (final row in records)
              Card(
                  child: Column(children: [
                ListTile(
                  title: Text('${row['key'] ?? row['title'] ?? '记忆'}'),
                  subtitle: Text('${row['value'] ?? ''}'),
                  onTap: () => showMemory(c, row),
                ),
                Row(children: [
                  TextButton(
                      onPressed: () => edit(c, m, row),
                      child: const Text('编辑')),
                  TextButton(
                      onPressed: () => toggle(c, m, row),
                      child: Text(row['status'] == 'active' ? '停用' : '激活')),
                  TextButton(
                      onPressed: () => remove(c, m, row),
                      child: const Text('删除')),
                ]),
              ])),
            Row(mainAxisAlignment: MainAxisAlignment.center, children: [
              TextButton(onPressed: previous, child: const Text('上一页')),
              Text('第 $page 页'),
              TextButton(onPressed: next, child: const Text('下一页')),
            ]),
          ]);
        },
      );
}
