// ignore_for_file: deprecated_member_use
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../../core/api.dart';

const noteLevels = ['系统级', '模块级', '功能级', '优化级'];

/// 日志由服务端实时提供；版本号是记录索引，不代表设备已安装该版本。
String notesPlatform() {
  if (kIsWeb) return 'web';
  return switch (defaultTargetPlatform) {
    TargetPlatform.android => 'android',
    TargetPlatform.iOS => 'ios',
    TargetPlatform.windows => 'windows',
    TargetPlatform.macOS => 'macos',
    TargetPlatform.linux => 'linux',
    _ => 'web',
  };
}

class NoteItem {
  final String date, level, title;
  final List<String> front, back;
  const NoteItem(this.date, this.level, this.title, this.front, this.back);
  factory NoteItem.fromJson(Map j) => NoteItem(
        j['date'] as String,
        j['level'] as String,
        j['title'] as String,
        List<String>.from(j['front'] as List),
        List<String>.from(j['back'] as List),
      );
  bool matches(String query) {
    final text = [
      title,
      level,
      date,
      ...front,
      ...back,
    ].join(' ').toLowerCase();
    return query
        .toLowerCase()
        .trim()
        .split(RegExp(r'\s+'))
        .every(text.contains);
  }
}

class NoteVersion {
  final String version, date, status;
  final List<NoteItem> entries;
  const NoteVersion(this.version, this.date, this.status, this.entries);
  factory NoteVersion.fromJson(Map j) => NoteVersion(
        j['version'] as String,
        j['date'] as String,
        j['status'] as String,
        (j['entries'] as List).map((e) => NoteItem.fromJson(e as Map)).toList(),
      );
  List<String> get dates => entries.map((e) => e.date).toSet().toList()
    ..sort((a, b) => b.compareTo(a));
}

/// 公开读接口不复用登录令牌。网络失败保留重试入口，不影响安装更新检查。
class ReleaseNotesRepository {
  final String Function() baseUrl;
  const ReleaseNotesRepository(this.baseUrl);
  Future<List<NoteVersion>> load(String platform) async {
    final api = Api(baseUrl());
    try {
      final response = await api.dio.get<dynamic>('/releases/notes/$platform');
      return (response.data as List)
          .map((e) => NoteVersion.fromJson(e as Map))
          .toList();
    } finally {
      api.dio.close();
    }
  }
}

class ReleaseNotesView extends StatefulWidget {
  final ReleaseNotesRepository repository;
  final Widget? updateHeader;
  const ReleaseNotesView({
    super.key,
    required this.repository,
    this.updateHeader,
  });
  @override
  State<ReleaseNotesView> createState() => _ReleaseNotesState();
}

class _ReleaseNotesState extends State<ReleaseNotesView> {
  List<NoteVersion> versions = [];
  int selected = 0;
  String date = '', query = '';
  bool loading = true, failed = false;
  final search = TextEditingController();
  final scroll = ScrollController();
  int request = 0;
  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    final id = ++request;
    setState(() {
      loading = true;
      failed = false;
    });
    try {
      final data = await widget.repository.load(notesPlatform());
      if (!mounted || id != request) return;
      setState(() {
        versions = data;
        selected = 0;
        date = data.isEmpty || data.first.dates.isEmpty
            ? ''
            : data.first.dates.first;
      });
    } catch (_) {
      if (mounted && id == request) setState(() => failed = true);
    } finally {
      if (mounted && id == request) setState(() => loading = false);
    }
  }

  void select(int index, [String? day]) {
    setState(() {
      selected = index;
      final dates = versions[index].dates;
      date = day ?? (dates.isEmpty ? '' : dates.first);
      query = '';
      search.clear();
    });
    if (scroll.hasClients) scroll.jumpTo(0);
  }

  @override
  void dispose() {
    request++;
    search.dispose();
    scroll.dispose();
    super.dispose();
  }

  Widget versionList(bool wide) {
    if (!wide) {
      return DropdownButtonFormField<int>(
        key: ValueKey(selected),
        initialValue: selected,
        decoration: const InputDecoration(labelText: '版本记录'),
        items: [
          for (var i = 0; i < versions.length; i++)
            DropdownMenuItem(
              value: i,
              child: Text('v${versions[i].version} · ${versions[i].date}'),
            ),
        ],
        onChanged: (i) {
          if (i != null) select(i);
        },
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Padding(padding: EdgeInsets.all(12), child: Text('版本记录')),
        for (var i = 0; i < versions.length; i++)
          ListTile(
            selected: i == selected,
            title: Text('v${versions[i].version}'),
            subtitle: Text(versions[i].date),
            onTap: () => select(i),
          ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    // 日志与渠道检查是两条独立请求。即使旧服务没有日志接口，也保留版本和检查按钮。
    if (loading || failed || versions.isEmpty) {
      return ListView(
        padding: const EdgeInsets.all(20),
        children: [
          if (widget.updateHeader != null) widget.updateHeader!,
          const SizedBox(height: 20),
          if (loading)
            const Center(child: CircularProgressIndicator())
          else if (failed) ...[
            const Center(child: Text('更新日志暂不可用')),
            TextButton(onPressed: load, child: const Text('重试')),
          ] else
            const Center(child: Text('暂无更新记录')),
        ],
      );
    }
    final current = versions[selected];
    final hits = query.trim().isEmpty
        ? <(int, NoteItem)>[]
        : [
            for (var i = 0; i < versions.length; i++)
              for (final e in versions[i].entries)
                if (e.matches(query) ||
                    versions[i].version.toLowerCase().contains(
                          query.toLowerCase().trim(),
                        ))
                  (i, e),
          ];
    return LayoutBuilder(
      builder: (context, box) {
        final wide = box.maxWidth >= 720;
        final body = ListView(
          controller: scroll,
          padding: const EdgeInsets.all(20),
          children: [
            if (widget.updateHeader != null) widget.updateHeader!,
            if (!wide) versionList(false),
            const SizedBox(height: 12),
            TextField(
              controller: search,
              decoration: const InputDecoration(
                labelText: '搜索更新内容',
                prefixIcon: Icon(Icons.search),
              ),
              onChanged: (v) => setState(() => query = v),
            ),
            if (query.trim().isNotEmpty)
              for (final hit in hits.take(40))
                ListTile(
                  title: Text(hit.$2.title),
                  subtitle: Text(
                    'v${versions[hit.$1].version} · ${hit.$2.date} · ${hit.$2.level}',
                  ),
                  onTap: () => select(hit.$1, hit.$2.date),
                ),
            if (query.trim().isNotEmpty && hits.isEmpty) const Text('没有匹配的更新'),
            if (hits.length > 40) const Text('仅显示前 40 条，请缩小搜索范围'),
            const SizedBox(height: 16),
            Text(
              'v${current.version}',
              style: Theme.of(context).textTheme.headlineSmall,
            ),
            Text(current.status),
            if (current.dates.isNotEmpty)
              DropdownButton<String>(
                value: date,
                isExpanded: true,
                items: [
                  for (final d in current.dates)
                    DropdownMenuItem(value: d, child: Text(d)),
                ],
                onChanged: (d) {
                  if (d != null) select(selected, d);
                },
              ),
            for (final level in noteLevels) ...[
              const Divider(),
              Text(level, style: Theme.of(context).textTheme.titleMedium),
              if (!current.entries.any(
                (e) => e.date == date && e.level == level,
              ))
                const Text('当日无记录'),
              for (final label in ['前端', '后端']) ...[
                if (current.entries.any(
                  (e) => e.date == date && e.level == level,
                )) ...[
                  Padding(
                    padding: const EdgeInsets.only(top: 8),
                    child: Text(
                      label,
                      style: Theme.of(context).textTheme.labelLarge,
                    ),
                  ),
                  for (final e in current.entries.where(
                    (e) => e.date == date && e.level == level,
                  ))
                    for (final line in label == '前端' ? e.front : e.back)
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 3),
                        child: Text('• ${e.title}：$line'),
                      ),
                ],
              ],
            ],
            TextButton(onPressed: load, child: const Text('刷新日志')),
          ],
        );
        return wide
            ? Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  SizedBox(
                    width: 210,
                    child: SingleChildScrollView(child: versionList(true)),
                  ),
                  const VerticalDivider(width: 1),
                  Expanded(child: body),
                ],
              )
            : body;
      },
    );
  }
}
