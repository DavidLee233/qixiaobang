import 'package:flutter/foundation.dart' show kIsWeb;
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import '../tasks/meeting_audio_page.dart' show audioTime;
import '../tasks/report_archive_page.dart';
import '../tasks/report_archive_repository.dart';
import '../tasks/report_plan.dart';
import 'desktop_model.dart';
import 'desktop_panels.dart';

/// 详情从当前登录下的 GET 生成一次只读快照。刷新、最小化和离开时
/// 丢弃正文及目录，迟到响应不能复活旧引用。改变窗口、字号、跳转章节、
/// 展开原话或勾选清单只操作本页，不重新取数、生成或同步任务。
class DesktopReader extends StatefulWidget {
  final DesktopSession session;
  final DeskEntry entry;
  const DesktopReader({super.key, required this.session, required this.entry});

  @override
  State<DesktopReader> createState() => _DesktopReaderState();
}

class _DesktopReaderState extends State<DesktopReader>
    with WidgetsBindingObserver {
  final scroll = ScrollController();
  final checked = <int>{};
  final anchors = <GlobalKey>[];
  bool busy = false;
  int generation = 0;
  String? error;
  Json? detail;
  DesktopSession get session => widget.session;
  DeskKind get kind => widget.entry.kind;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    load();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    scroll.dispose();
    super.dispose();
  }

  void clear() {
    generation++;
    detail = null;
    checked.clear();
    anchors.clear();
    busy = false;
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.hidden ||
        state == AppLifecycleState.paused) {
      setState(() {
        clear();
        error = '窗口已隐藏，请刷新后继续阅读。';
      });
    }
  }

  Future<void> load() async {
    if (busy || !session.active) return;
    setState(() {
      clear();
      error = null;
      busy = true;
    });
    final current = generation;
    try {
      final value = await session.detail(widget.entry);
      if (mounted && session.active && current == generation) {
        detail = value;
        anchors.addAll(List.generate(sections.length, (_) => GlobalKey()));
      }
    } catch (failure) {
      if (mounted && current == generation) error = deskFailure(failure);
    } finally {
      if (mounted && current == generation) setState(() => busy = false);
    }
  }

  Json? get result {
    final value = detail?['result'];
    if (!kind.isTask ||
        value is! Json ||
        (value['schema'] != null && value['schema'] != '${kind.name}.v1')) {
      return null;
    }
    return value;
  }

  List<Json> get sections => rows(result?['sections']);

  void jump(int index) {
    final target = anchors[index].currentContext;
    if (target != null) {
      Scrollable.ensureVisible(target,
          duration: const Duration(milliseconds: 220), curve: Curves.easeOut);
    }
  }

  void archives() {
    if (!session.active) return;
    final repository =
        ReportArchiveRepository(session.repository.api, widget.entry.id);
    Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => ReportArchivePage(repository: repository)));
  }

  @override
  Widget build(BuildContext context) {
    final width = MediaQuery.sizeOf(context).width;
    final wide = width >= 1200;
    final data = detail;
    final font = session.fontSize;
    final article = data == null ? null : body(data, wide);
    return Scaffold(
      backgroundColor: const Color(0xfffaf9f6),
      appBar: AppBar(
        backgroundColor: const Color(0xfffaf9f6),
        toolbarHeight: width < 840 ? 56 : 64,
        titleSpacing: 0,
        centerTitle: false,
        title: Text('${kind.label}${width < 400 ? '' : '阅读'}',
            style: const TextStyle(fontSize: 18)),
        actions: [
          IconButton(
              tooltip: '缩小正文',
              onPressed: font > 14 ? () => session.resizeText(-1) : null,
              icon: const Icon(Icons.text_decrease, size: 19)),
          Text('$font', style: const TextStyle(fontSize: 13, color: deskMuted)),
          IconButton(
              tooltip: '放大正文',
              onPressed: font < 21 ? () => session.resizeText(1) : null,
              icon: const Icon(Icons.text_increase, size: 19)),
          IconButton(
              tooltip: '刷新详情',
              onPressed: busy ? null : load,
              icon: const Icon(Icons.refresh, size: 19)),
          if (width >= 840) const SizedBox(width: 24),
        ],
      ),
      body: !session.active
          ? const Center(child: Text(deskExpired))
          : busy
              ? const Align(
                  alignment: Alignment.topCenter,
                  child: LinearProgressIndicator())
              : article ??
                  Center(
                      child: Column(mainAxisSize: MainAxisSize.min, children: [
                    Text(error ?? '暂时无法查看内容。'),
                    TextButton(onPressed: load, child: const Text('重新加载')),
                  ])),
    );
  }

  Widget body(Json data, bool wide) {
    final parts = sections;
    final sources = rows(result?['sources']);
    final actions = rows(result?['action_items']);
    final transcript = result?['transcript'];
    final segments = {
      if (transcript is Map)
        for (final segment in rows(transcript['segments']))
          if (deskText(segment['segment_id']).isNotEmpty)
            deskText(segment['segment_id']): segment,
    };
    final title = deskText(data[kind == DeskKind.memory ? 'key' : 'title']);
    final meta = [
      if (widget.entry.date.isNotEmpty) widget.entry.date,
      if (data['version'] is int) '版本 ${data['version']}',
      if (parts.isNotEmpty) '${parts.length} 个章节',
      if (kind == DeskKind.document)
        data['scope'] == 'company' ? '企业共享' : '仅本人',
    ];
    final style = TextStyle(
        fontSize: session.fontSize.toDouble(), height: 1.9, color: deskInk);
    final directory =
        DeskCard(kind == DeskKind.report ? '报告目录' : '纪要目录', children: [
      for (int i = 0; i < parts.length; i++)
        TextButton(
            style: TextButton.styleFrom(alignment: Alignment.centerLeft),
            onPressed: () => jump(i),
            child: Text(
                '${(i + 1).toString().padLeft(2, '0')}    ${deskText(parts[i]['heading'])}',
                maxLines: 2,
                overflow: TextOverflow.ellipsis)),
    ]);
    final rail = <Widget>[
      if (parts.isNotEmpty && wide) directory,
      if (actions.isNotEmpty)
        DeskCard('跟进事项',
            trailing: Text('${checked.length} / ${actions.length}'),
            children: [
              LinearProgressIndicator(
                  value: checked.length / actions.length, color: deskGold),
              const Padding(
                  padding: EdgeInsets.symmetric(vertical: 10),
                  child: Text('仅本页核对，刷新或离开后清空',
                      style: TextStyle(color: deskMuted, fontSize: 12))),
              for (int i = 0; i < actions.length; i++)
                CheckboxListTile(
                    contentPadding: EdgeInsets.zero,
                    controlAffinity: ListTileControlAffinity.leading,
                    title: Text(
                        deskText(actions[i]['action'] ?? actions[i]['text'])),
                    subtitle: Text([
                      deskText(actions[i]['owner']),
                      deskText(actions[i]['due_at'])
                    ].where((s) => s.isNotEmpty).join(' · ')),
                    value: checked.contains(i),
                    onChanged: (v) => setState(() {
                          if (v == true) {
                            checked.add(i);
                          } else {
                            checked.remove(i);
                          }
                        })),
            ]),
      if (sources.isNotEmpty)
        DeskCard('参考资料', trailing: Text('${sources.length} 份'), children: [
          for (final source in sources) _source(source),
        ]),
      if (kind == DeskKind.report)
        OutlinedButton.icon(
            onPressed: archives,
            icon: const Icon(Icons.history),
            label: const Text('报告历史归档')),
    ];

    final text = switch (kind) {
      DeskKind.document => deskText(data['content']),
      DeskKind.memory => deskText(data['value']),
      _ => deskText(result?['summary']),
    };
    final pad = MediaQuery.sizeOf(context).width < 840
        ? 16.0
        : wide
            ? 32.0
            : 24.0;
    final article = SingleChildScrollView(
      controller: scroll,
      padding: const EdgeInsets.symmetric(vertical: 20),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text(kind.label,
            style:
                const TextStyle(color: deskGold, fontWeight: FontWeight.w600)),
        const SizedBox(height: 8),
        _readable(title, style: Theme.of(context).textTheme.headlineMedium),
        if (meta.isNotEmpty) ...[
          const SizedBox(height: 10),
          Text(meta.join('    ·    '),
              style: const TextStyle(fontSize: 13, color: deskMuted)),
        ],
        const SizedBox(height: 20),
        if (!wide && parts.isNotEmpty) ...[
          directory,
          const SizedBox(height: 16)
        ],
        Material(
          color: Colors.white,
          shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(16),
              side: const BorderSide(color: deskLine)),
          child: Padding(
            padding: EdgeInsets.all(pad < 24 ? 16 : 26),
            child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (text.isNotEmpty) _readable(text, style: style),
                  if (parts.isEmpty && text.isEmpty)
                    Text(reportProgressLabel(data) ?? '暂无可查看的正文，请核对任务状态或资料权限。'),
                  for (int i = 0; i < parts.length; i++) ...[
                    if (i > 0 || text.isNotEmpty)
                      const Divider(height: 44, color: deskLine),
                    Text(deskText(parts[i]['heading']),
                        key: anchors[i],
                        style: const TextStyle(
                            fontSize: 19, fontWeight: FontWeight.w600)),
                    const SizedBox(height: 12),
                    _readable(deskText(parts[i]['body']), style: style),
                    if (parts[i]['source_ids'] case final List ids)
                      for (final id in ids.whereType<String>())
                        if (segments[id] case final segment?)
                          _quote(segment, style)
                        else
                          for (final source
                              in sources.where((s) => s['source_id'] == id))
                            _source(source),
                  ],
                ]),
          ),
        ),
        if (!wide)
          for (final item in rail) ...[const SizedBox(height: 16), item],
      ]),
    );
    return Padding(
      padding: EdgeInsets.symmetric(horizontal: pad),
      child: Center(
          child: ConstrainedBox(
        constraints:
            BoxConstraints(maxWidth: wide && rail.isNotEmpty ? 1100 : 900),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Expanded(child: article),
          if (wide && rail.isNotEmpty) ...[
            const SizedBox(width: 24),
            SizedBox(
                width: 280,
                child: ListView(
                    primary: false,
                    padding: const EdgeInsets.symmetric(vertical: 20),
                    children: [
                      for (final item in rail) ...[
                        item,
                        const SizedBox(height: 16)
                      ]
                    ])),
          ],
        ]),
      )),
    );
  }

  // Web 的只读 SelectableText 在 Chrome 无障碍树中可能是空的禁用输入框。
  // 显式提供当前可见文本，仍允许鼠标选择，清空页面时一起卸载。
  SelectableText _readable(String text, {TextStyle? style}) =>
      SelectableText(text, style: style, semanticsLabel: kIsWeb ? text : null);

  // 引用仅按当前成果内的编号解析。定位文字不可作为 URL、接口路径
  // 或工具指令；引用转写片段也不触发原音读取。
  Widget _source(Json source) => ExpansionTile(
          tilePadding: EdgeInsets.zero,
          dense: true,
          leading: const Icon(Icons.link, size: 18, color: deskGold),
          title: Text(deskText(source['title']),
              maxLines: 2, overflow: TextOverflow.ellipsis),
          expandedAlignment: Alignment.centerLeft,
          children: [
            _readable([
              deskText(source['location']),
              if (source['version'] is int) '版本 ${source['version']}',
            ].where((s) => s.isNotEmpty).join(' · '))
          ]);

  Widget _quote(Json segment, TextStyle style) {
    final start = segment['start_ms'];
    return ExpansionTile(
      tilePadding: EdgeInsets.zero,
      dense: true,
      expandedAlignment: Alignment.centerLeft,
      leading: const Icon(Icons.format_quote, size: 18, color: deskGold),
      title: Text([
        '查看原话',
        if (start is int && start >= 0) audioTime(start),
        if (deskText(segment['speaker_label']).isNotEmpty)
          deskText(segment['speaker_label']),
      ].join('  ·  ')),
      children: [_readable(deskText(segment['content']), style: style)],
    );
  }
}
