import 'dart:async';

// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'desktop_model.dart';
import 'desktop_panels.dart';

/// 没有跨资源全文检索接口。只在已授权的分页摘要中匹配标题，
/// 不外发输入词，也不从各业务页私下抓取缓存、正文或候选记忆。
class DesktopSearch extends StatefulWidget {
  final DesktopSession session;
  final DeskKind? initial;
  const DesktopSearch({super.key, required this.session, this.initial});

  @override
  State<DesktopSearch> createState() => _DesktopSearchState();
}

class _DesktopSearchState extends State<DesktopSearch> {
  late DeskKind? selected = widget.initial;
  late final catalogs = {
    for (final kind in DeskKind.values)
      kind: kind == DeskKind.conversation
          ? widget.session.history
          : DesktopCatalog(widget.session, kind),
  };
  late final changes = Listenable.merge([widget.session, ...catalogs.values]);
  final field = TextEditingController();
  final scroll = ScrollController();
  Timer? delay;
  String term = '';
  int cursor = 0;

  Iterable<DesktopCatalog> get visible {
    if (selected != null) return [catalogs[selected]!];
    if (term.isEmpty) return [widget.session.history];
    return catalogs.values;
  }

  @override
  void initState() {
    super.initState();
    fetch();
    field.addListener(updateQuery);
  }

  void fetch() {
    if (!mounted || !widget.session.active) return;
    for (final catalog in visible) {
      if (!catalog.started) catalog.load();
    }
  }

  void resetPosition() {
    cursor = 0;
    if (scroll.hasClients) scroll.jumpTo(0);
  }

  void updateQuery() {
    if (!field.value.composing.isCollapsed) {
      delay?.cancel();
      return;
    }
    final value = field.text.trim().toLowerCase();
    if (value == term && (delay?.isActive ?? false)) return;
    delay?.cancel();
    if (value != term) {
      setState(() {
        term = value;
        resetPosition();
      });
    }
    // 只为尚未读取的类别启动一次延时；输入、退格、切换和关窗可取消。
    if (visible.any((catalog) => !catalog.started)) {
      delay = Timer(const Duration(milliseconds: 300), () {
        // 路由退出动画中仍然 mounted。此时关窗或选中对话均不应再查询。
        if (mounted && ModalRoute.isCurrentOf(context) == true) fetch();
      });
    }
  }

  void choose(DeskKind? kind) {
    delay?.cancel();
    setState(() {
      selected = kind;
      resetPosition();
    });
    fetch();
  }

  @override
  void dispose() {
    delay?.cancel();
    field.dispose();
    scroll.dispose();
    for (final catalog in catalogs.values) {
      if (catalog != widget.session.history) catalog.dispose();
    }
    super.dispose();
  }

  void open(DeskEntry entry) {
    if (!widget.session.active || ModalRoute.isCurrentOf(context) != true) {
      return;
    }
    Navigator.pop(context, entry);
  }

  void move(int delta, int count, double extent) {
    if (count == 0) return;
    setState(() => cursor = (cursor + delta).clamp(0, count - 1));
    if (!scroll.hasClients) return;
    final top = cursor * extent;
    final height = scroll.position.viewportDimension;
    if (top < scroll.offset) {
      scroll.jumpTo(top);
    } else if (top + extent > scroll.offset + height) {
      scroll.jumpTo(top + extent - height);
    }
  }

  @override
  Widget build(BuildContext context) => Dialog(
      backgroundColor: Colors.white,
      insetPadding: const EdgeInsets.all(16),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
      child: ListenableBuilder(
          listenable: changes,
          builder: (context, _) {
            if (!widget.session.active) {
              return const Padding(
                  padding: EdgeInsets.all(24), child: Text(deskExpired));
            }
            return _content(context);
          }));

  Widget _content(BuildContext context) {
    final results = [
      for (final catalog in visible)
        for (final entry in catalog.entries)
          if (entry.title.toLowerCase().contains(term)) entry,
    ];
    final loading = visible.any((catalog) => catalog.busy || !catalog.started);
    final extent = 38 + MediaQuery.textScalerOf(context).scale(30);
    final index = results.isEmpty ? -1 : cursor.clamp(0, results.length - 1);
    final compact = MediaQuery.sizeOf(context).height < 360;
    return SizedBox(
      width: 620,
      height: 540,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(18, 12, 18, 16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          if (!compact)
            Row(children: [
              const Expanded(
                  child: Text('搜索工作区',
                      style: TextStyle(
                          color: deskInk,
                          fontWeight: FontWeight.w600,
                          fontSize: 18))),
              if (visible.length == 1)
                IconButton(
                    tooltip: '刷新${visible.first.kind.label}',
                    onPressed: visible.first.busy ? null : visible.first.load,
                    icon: const Icon(Icons.refresh, size: 19)),
              IconButton(
                  tooltip: '关闭',
                  onPressed: () => Navigator.pop(context),
                  icon: const Icon(Icons.close, size: 20)),
            ]),
          _queryField(results, index, extent),
          SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(children: [
                for (final kind in [null, ...DeskKind.values])
                  Padding(
                      padding:
                          const EdgeInsets.only(right: 6, top: 6, bottom: 6),
                      child: ChoiceChip(
                          label: Text(kind?.label ?? '全部'),
                          selected: selected == kind,
                          showCheckmark: false,
                          selectedColor: deskTint,
                          onSelected: (_) => choose(kind))),
              ])),
          if (!compact)
            Text(
                selected == null && term.isEmpty
                    ? '最近对话 · 输入关键词查找其他资料'
                    : '仅匹配已加载的标题，可在列表末尾继续加载',
                style: const TextStyle(fontSize: 12, color: deskMuted)),
          const SizedBox(height: 6),
          if (loading)
            const LinearProgressIndicator(minHeight: 2)
          else
            const Divider(height: 2, color: deskLine),
          Expanded(
              child: CustomScrollView(controller: scroll, slivers: [
            SliverFixedExtentList.builder(
                itemExtent: extent,
                itemCount: results.length,
                itemBuilder: (_, i) => _row(results[i], i == index)),
            SliverList.list(children: [
              if (!loading &&
                  results.isEmpty &&
                  !visible.any((c) => c.error != null))
                Padding(
                    padding: const EdgeInsets.all(24),
                    child: Center(
                        child: Text(
                            term.isEmpty ? '暂无可查看的内容' : '没有找到相关内容，请换一个关键词。'))),
              for (final catalog in visible)
                if (catalog.error != null)
                  ListTile(
                      title: Text('${catalog.kind.label} · ${catalog.error}'),
                      trailing: TextButton(
                          onPressed: catalog.load, child: const Text('重试')))
                else if (catalog.more)
                  TextButton(
                      onPressed:
                          catalog.busy ? null : () => catalog.load(next: true),
                      child: Text('加载更多${catalog.kind.label}')),
            ]),
          ])),
        ]),
      ),
    );
  }

  Widget _queryField(List<DeskEntry> results, int index, double extent) {
    void submit() {
      if (index >= 0 && field.value.composing.isCollapsed) open(results[index]);
    }

    return Focus(
      skipTraversal: true,
      onKeyEvent: (_, event) {
        if (!field.value.composing.isCollapsed || event is KeyUpEvent) {
          return KeyEventResult.ignored;
        }
        final key = event.logicalKey;
        if (key == LogicalKeyboardKey.enter ||
            key == LogicalKeyboardKey.numpadEnter) {
          if (event is KeyDownEvent) submit();
          return KeyEventResult.handled;
        }
        if (key == LogicalKeyboardKey.arrowDown ||
            key == LogicalKeyboardKey.arrowUp) {
          move(key == LogicalKeyboardKey.arrowDown ? 1 : -1, results.length,
              extent);
          return KeyEventResult.handled;
        }
        return KeyEventResult.ignored;
      },
      child: TextField(
        controller: field,
        autofocus: true,
        textInputAction: TextInputAction.search,
        onSubmitted: (_) => submit(),
        decoration: InputDecoration(
          prefixIcon: const Icon(Icons.search),
          hintText: '按标题或记忆名称搜索',
          border: OutlineInputBorder(borderRadius: BorderRadius.circular(12)),
          suffixIcon: field.text.isEmpty
              ? null
              : IconButton(
                  tooltip: '清空搜索',
                  onPressed: field.clear,
                  icon: const Icon(Icons.clear)),
        ),
      ),
    );
  }

  Widget _row(DeskEntry entry, bool active) => Material(
      color: active ? deskTint : Colors.transparent,
      borderRadius: BorderRadius.circular(10),
      child: InkWell(
        onTap: () => open(entry),
        borderRadius: BorderRadius.circular(10),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 10),
          child: Row(children: [
            entry.kind.badge,
            const SizedBox(width: 12),
            Expanded(
                child: Column(
                    mainAxisAlignment: MainAxisAlignment.center,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                  Text(entry.title,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                          fontWeight: FontWeight.w500, fontSize: 15)),
                  Text(
                      [entry.kind.label, if (entry.date.isNotEmpty) entry.date]
                          .join('  ·  '),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(fontSize: 12, color: deskMuted)),
                ])),
            Icon(active ? Icons.keyboard_return : Icons.chevron_right,
                color: deskMuted, size: 18),
          ]),
        ),
      ));
}
