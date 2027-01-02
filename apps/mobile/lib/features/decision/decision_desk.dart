// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import '../../core/resource.dart';
import '../../core/desktop.dart';
import '../desktop/desktop_model.dart';
import '../desktop/desktop_panels.dart';
import '../desktop/desktop_workspace.dart';
import '../matters/matters_page.dart';
import '../actions/actions_page.dart';
import '../dashboard/dashboard_entry.dart';

/// 桌面决策首页只负责排版和转交意图，复用手机的控制器及受限操作。
/// 模板写入草稿，进入对话仍需用户明确操作，页面不自动发送材料。
class DecisionDesk extends StatelessWidget implements DesktopSource {
  @override
  final Repository repository;
  final TextEditingController input;
  final List<String> templates;
  final VoidCallback attachments, history, knowledge, start, create;
  final VoidCallback? metrics;
  final VoidCallback? dashboard;
  final VoidCallback? voice;
  const DecisionDesk(
      {super.key,
      this.voice,
      this.metrics,
      this.dashboard,
      required this.repository,
      required this.input,
      required this.templates,
      required this.attachments,
      required this.history,
      required this.knowledge,
      required this.start,
      required this.create});

  @override
  Widget build(BuildContext context) {
    final desk = DesktopScope.of(context);
    if (desk == null || !identical(desk.session.repository, repository)) {
      return DesktopWorkspace(repository: repository, builder: build);
    }
    if (!desk.session.active) {
      return const Scaffold(body: Center(child: Text(deskExpired)));
    }
    final mac = defaultTargetPlatform == TargetPlatform.macOS;
    // Web 只由工作区统一处理快捷键，不能抢走浏览器地址栏搜索。
    if (desk.browser) return _page(context, desk, mac);
    return CallbackShortcuts(
        bindings: {
          SingleActivator(LogicalKeyboardKey.keyK,
              meta: mac,
              control: !mac,
              includeRepeats: false): () => desk.search(context),
        },
        child: Focus(
            autofocus: true,
            skipTraversal: true,
            child: _page(context, desk, mac)));
  }

  Widget _page(BuildContext context, DesktopScope desk, bool mac) {
    const ink = Color(0xff24272d), gold = Color(0xff967034);
    const line = Color(0xffe7e5df);
    final width = MediaQuery.sizeOf(context).width;
    final wide = width >= workspaceColumnsWidth;
    final searchKey = searchShortcut(browser: desk.browser, mac: mac);
    final inset = wide
        ? 32.0
        : width < workspaceSidebarWidth
            ? 16.0
            : 24.0;
    void act(VoidCallback callback) {
      if (desk.session.active) callback();
    }

    void panel() {
      if (!desk.session.active) return;
      if (desk.browser && !desk.session.history.started) {
        desk.session.history.load();
      }
      showDialog<void>(
          context: context,
          builder: (c) => Dialog(
              child: SizedBox(
                  width: 380,
                  child: ListenableBuilder(
                      listenable: desk.session,
                      builder: (_, __) => SingleChildScrollView(
                            padding: const EdgeInsets.all(20),
                            child: !context.mounted || !desk.session.active
                                ? const Text(deskExpired)
                                : Column(children: [
                                    Row(children: [
                                      const Expanded(
                                          child: Text('决策资料',
                                              style: TextStyle(fontSize: 18))),
                                      IconButton(
                                          tooltip: '关闭',
                                          onPressed: () => Navigator.pop(c),
                                          icon: const Icon(Icons.close)),
                                    ]),
                                    DesktopRail(
                                        desk: desk,
                                        anchor: context,
                                        attachments: attachments,
                                        history: history,
                                        knowledge: knowledge),
                                  ]),
                          )))));
    }

    final composer =
        Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      if (dashboard case final open?) DashboardEntry(() => act(open)),
      Text('让经营问题，更清晰',
          style:
              Theme.of(context).textTheme.headlineMedium?.copyWith(color: ink)),
      const SizedBox(height: 10),
      const Text('结合企业资料，梳理问题与行动方向',
          style: TextStyle(color: Color(0xff6c7075))),
      const SizedBox(height: 28),
      DecoratedBox(
          decoration: BoxDecoration(
              color: Colors.white,
              border: Border.all(color: line),
              borderRadius: BorderRadius.circular(16),
              boxShadow: const [
                BoxShadow(
                    color: Color(0x09000000),
                    blurRadius: 18,
                    offset: Offset(0, 6))
              ]),
          child: Padding(
              padding: const EdgeInsets.all(20),
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Focus(
                        skipTraversal: true,
                        onKeyEvent: (_, event) {
                          // 输入法组词、换行和按住回车都不能创建多份对话。
                          if ((event.logicalKey != LogicalKeyboardKey.enter &&
                                  event.logicalKey !=
                                      LogicalKeyboardKey.numpadEnter) ||
                              HardwareKeyboard.instance.isShiftPressed ||
                              (desk.browser &&
                                  (HardwareKeyboard.instance.isAltPressed ||
                                      HardwareKeyboard.instance.isMetaPressed ||
                                      HardwareKeyboard
                                          .instance.isControlPressed)) ||
                              !input.value.composing.isCollapsed) {
                            return KeyEventResult.ignored;
                          }
                          if (event is KeyDownEvent) act(start);
                          return KeyEventResult.handled;
                        },
                        child: TextField(
                            controller: input,
                            minLines: 4,
                            maxLines: 8,
                            decoration: const InputDecoration(
                                hintText: '描述你的经营问题…',
                                border: InputBorder.none,
                                contentPadding: EdgeInsets.zero))),
                    const Divider(color: line, height: 30),
                    Wrap(
                        alignment: WrapAlignment.spaceBetween,
                        spacing: 8,
                        runSpacing: 6,
                        children: [
                          TextButton.icon(
                              onPressed: () => act(attachments),
                              icon: const Icon(Icons.attach_file, size: 18),
                              label: const Text('文件管理')),
                          if (voice case final open?)
                            IconButton(
                              tooltip: '短语音输入',
                              onPressed: () => act(open),
                              icon: const Icon(Icons.mic_none),
                            ),
                          FilledButton.icon(
                              onPressed: () => act(start),
                              icon: const Icon(Icons.arrow_forward, size: 18),
                              style: FilledButton.styleFrom(
                                  backgroundColor: ink,
                                  padding: const EdgeInsets.symmetric(
                                      horizontal: 22, vertical: 18),
                                  shape: RoundedRectangleBorder(
                                      borderRadius: BorderRadius.circular(10))),
                              label: const Text('进入对话')),
                        ]),
                  ]))),
      const SizedBox(height: 32),
      const Text('从一个问题开始',
          style: TextStyle(fontSize: 18, fontWeight: FontWeight.w600)),
      const SizedBox(height: 12),
      for (final template in templates)
        Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Material(
                borderRadius: BorderRadius.circular(12),
                color: Colors.white,
                child: ListTile(
                    shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(12),
                        side: const BorderSide(color: line)),
                    title: Text(template),
                    trailing:
                        const Icon(Icons.north_west, color: gold, size: 18),
                    onTap: () => act(() => input.value = TextEditingValue(
                        text: template,
                        selection: TextSelection.collapsed(
                            offset: template.length)))))),
      const Text('模板仅填入输入框。Enter 进入对话，Shift + Enter 换行。确认资料后再发送。',
          style: TextStyle(color: Color(0xff6c7075), fontSize: 13)),
    ]);
    return Scaffold(
      appBar: AppBar(
          toolbarHeight: 64,
          backgroundColor: const Color(0xfffaf9f6),
          centerTitle: false,
          titleSpacing: inset,
          title: const Text('决策', style: TextStyle(fontSize: 18)),
          actions: [
            if (metrics case final open?)
              TextButton.icon(
                  onPressed: () => act(open),
                  icon: const Icon(Icons.insights_outlined, size: 18),
                  label: const Text('经营指标')),
            TextButton.icon(
                onPressed: () => act(() => openActions(context, repository)),
                icon: const Icon(Icons.task_alt, size: 18),
                label: const Text('行动中心')),
            TextButton.icon(
                onPressed: () => act(() => openMatters(context, repository)),
                icon: const Icon(Icons.assignment_outlined, size: 18),
                label: const Text('经营事项')),
            if (width >= 650 && (!desk.browser || wide))
              TextButton.icon(
                  onPressed: () => desk.search(context),
                  icon: const Icon(Icons.search, size: 18),
                  style: TextButton.styleFrom(foregroundColor: deskMuted),
                  label: Text('搜索   $searchKey'))
            else
              IconButton(
                  onPressed: () => desk.search(context),
                  tooltip: desk.browser ? '搜索工作区  $searchKey' : '搜索工作区',
                  icon: const Icon(Icons.search)),
            if (!wide)
              IconButton(
                  tooltip: '打开侧边资料',
                  icon: const Icon(Icons.view_sidebar_outlined),
                  onPressed: panel),
            const SizedBox(width: 10),
            FilledButton.icon(
                style: FilledButton.styleFrom(
                    backgroundColor: ink,
                    shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(10))),
                onPressed: () => act(create),
                icon: const Icon(Icons.add),
                label: const Text('新对话')),
            SizedBox(width: inset),
          ]),
      body: Padding(
          padding: EdgeInsets.symmetric(horizontal: inset),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Expanded(
                child: Center(
                    child: ConstrainedBox(
                        constraints: const BoxConstraints(maxWidth: 900),
                        child: ListView(
                            padding: const EdgeInsets.symmetric(vertical: 24),
                            children: [composer])))),
            if (wide) ...[
              const SizedBox(width: 24),
              SizedBox(
                  width: 280,
                  child: ListView(
                      primary: false,
                      padding: const EdgeInsets.symmetric(vertical: 24),
                      children: [
                        DesktopRail(
                            desk: desk,
                            attachments: attachments,
                            history: history,
                            knowledge: knowledge)
                      ])),
            ],
          ])),
    );
  }
}
