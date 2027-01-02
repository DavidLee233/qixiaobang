// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter/foundation.dart';
import 'desktop.dart';
import '../features/desktop/desktop_workspace.dart';
import '../features/desktop/desktop_panels.dart';

const _items = [
  (Icons.chat_bubble_outline, '决策'),
  (Icons.mic_none, '会议'),
  (Icons.description_outlined, '报告'),
  (Icons.psychology_outlined, '记忆'),
  (Icons.person_outline, '我的'),
];

/// 只负责响应窗口和键盘；身份、权限和页面状态由同一个 Shell 管理。
/// 窄窗切换时保持 IndexedStack 在同一棵子树，避免销毁表单或重复请求。
class WorkspaceFrame extends StatelessWidget {
  final int index;
  final ValueChanged<int> select;
  final Widget content;
  final bool browser;
  const WorkspaceFrame(
      {super.key,
      this.browser = kIsWeb,
      required this.index,
      required this.select,
      required this.content});

  Widget get bottom => NavigationBar(
        selectedIndex: index,
        onDestinationSelected: select,
        destinations: [
          for (final item in _items)
            NavigationDestination(icon: Icon(item.$1), label: item.$2)
        ],
      );

  @override
  Widget build(BuildContext context) {
    if (!browser && !nativeDesktop) {
      return Scaffold(body: content, bottomNavigationBar: bottom);
    }
    final decision = desktopDecision(content);
    if (decision == null) return _desktop(context);
    return DesktopWorkspace(
        repository: decision.repository,
        browser: browser,
        historyVisible: !browser ||
            MediaQuery.sizeOf(context).width >= workspaceColumnsWidth,
        decisionActive: decision.active,
        builder: _desktop);
  }

  // Shift 会把数字映射到标点，按物理数字行识别；不注册浏览器的
  // Ctrl/Cmd+数字、Ctrl/Cmd+K，也不在弹窗、组词或长按时切换页面。
  KeyEventResult _browserKey(BuildContext context, DesktopScope? desk,
      FocusNode node, KeyEvent event) {
    final keys = HardwareKeyboard.instance;
    if (event is! KeyDownEvent ||
        !keys.isAltPressed ||
        !keys.isShiftPressed ||
        keys.isControlPressed ||
        keys.isMetaPressed ||
        ModalRoute.isCurrentOf(context) != true) {
      return KeyEventResult.ignored;
    }
    final field = FocusManager.instance.primaryFocus?.context
        ?.findAncestorWidgetOfExactType<EditableText>();
    if (field != null && !field.controller.value.composing.isCollapsed) {
      return KeyEventResult.ignored;
    }
    if (event.physicalKey == PhysicalKeyboardKey.keyK && desk != null) {
      desk.search(context);
      return KeyEventResult.handled;
    }
    const digits = [
      PhysicalKeyboardKey.digit1,
      PhysicalKeyboardKey.digit2,
      PhysicalKeyboardKey.digit3,
      PhysicalKeyboardKey.digit4,
      PhysicalKeyboardKey.digit5,
    ];
    final target = digits.indexOf(event.physicalKey);
    if (target < 0) return KeyEventResult.ignored;
    if (target != index) {
      node.requestFocus();
      select(target);
    }
    return KeyEventResult.handled;
  }

  Widget _desktop(BuildContext context) {
    final desk = DesktopScope.of(context);
    final width = MediaQuery.sizeOf(context).width;
    final narrow = width < workspaceSidebarWidth;
    final mac = defaultTargetPlatform == TargetPlatform.macOS;
    const digits = [
      LogicalKeyboardKey.digit1,
      LogicalKeyboardKey.digit2,
      LogicalKeyboardKey.digit3,
      LogicalKeyboardKey.digit4,
      LogicalKeyboardKey.digit5
    ];
    return CallbackShortcuts(
      bindings: browser
          ? const {}
          : {
              if (desk != null)
                SingleActivator(LogicalKeyboardKey.keyK,
                    control: !mac,
                    meta: mac,
                    includeRepeats: false): () => desk.search(context),
              for (int i = 0; i < _items.length; i++)
                SingleActivator(digits[i],
                    control: !mac,
                    meta: mac,
                    includeRepeats: false): () => select(i),
            },
      child: Focus(
          autofocus: true,
          skipTraversal: true,
          onKeyEvent: browser && !narrow
              ? (node, event) => _browserKey(context, desk, node, event)
              : null,
          child: Scaffold(
            bottomNavigationBar: !narrow
                ? null
                : browser || desk == null
                    ? bottom
                    : Row(children: [
                        Expanded(child: bottom),
                        IconButton(
                            tooltip: '搜索工作区',
                            onPressed: () => desk.search(context),
                            icon: const Icon(Icons.search)),
                      ]),
            body: Row(children: [
              if (!narrow)
                _SideMenu(
                    index: index,
                    select: select,
                    expanded: width >= workspaceColumnsWidth,
                    browser: browser,
                    mac: mac)
              else
                const SizedBox.shrink(),
              Expanded(
                  child: Center(
                      child: ConstrainedBox(
                constraints: BoxConstraints(
                    maxWidth: index == 0 && width >= workspaceColumnsWidth
                        ? 1164
                        : 1100),
                child: content,
              ))),
            ]),
          )),
    );
  }
}

class _SideMenu extends StatelessWidget {
  final int index;
  final ValueChanged<int> select;
  final bool expanded, mac, browser;
  const _SideMenu(
      {required this.index,
      required this.select,
      required this.browser,
      required this.expanded,
      required this.mac});

  @override
  Widget build(BuildContext context) {
    final desk = DesktopScope.of(context);
    final searchKey = searchShortcut(browser: browser, mac: mac);
    return Material(
        color: const Color(0xff24272d),
        child: SizedBox(
          width: expanded ? 224 : 76,
          child: ListView(
              primary: false,
              padding: EdgeInsets.symmetric(
                  horizontal: expanded ? 16 : 10, vertical: 24),
              children: [
                Row(
                    mainAxisAlignment: expanded
                        ? MainAxisAlignment.start
                        : MainAxisAlignment.center,
                    children: [
                      if (expanded) const SizedBox(width: 10),
                      const Icon(Icons.business_center_outlined,
                          size: 29, color: Color(0xffe1c28c)),
                      if (expanded) ...[
                        const SizedBox(width: 12),
                        const Flexible(
                            child: Text('企小帮',
                                style: TextStyle(
                                    fontFamily: 'QxbSerif',
                                    fontSize: 23,
                                    fontWeight: FontWeight.w600,
                                    color: Colors.white,
                                    letterSpacing: 1.8))),
                      ],
                    ]),
                const SizedBox(height: 18),
                const Divider(color: Color(0x22ffffff)),
                const SizedBox(height: 16),
                for (int i = 0; i < _items.length; i++) _destination(i),
                if (desk != null) ...[
                  const Divider(color: Color(0x22ffffff), height: 30),
                  if (index != 0 || !expanded)
                    Tooltip(
                      message: '搜索工作区  $searchKey',
                      child: TextButton(
                        onPressed: () => desk.search(context),
                        style: TextButton.styleFrom(
                            foregroundColor: const Color(0xffd4d5d8)),
                        child: Row(
                            mainAxisAlignment: MainAxisAlignment.center,
                            children: [
                              const Icon(Icons.search, size: 20),
                              if (expanded) ...[
                                const SizedBox(width: 10),
                                const Expanded(child: Text('搜索')),
                                Text(searchKey,
                                    style: const TextStyle(fontSize: 12)),
                              ],
                            ]),
                      ),
                    ),
                  if (expanded) DesktopRecent(desk: desk, dark: true),
                ],
              ]),
        ));
  }

  Widget _destination(int i) {
    final active = index == i;
    final item = _items[i];
    final key = "${browser ? browserChord : mac ? '⌘' : 'Ctrl+'}${i + 1}";
    final color = active ? const Color(0xfff5d49c) : const Color(0xffd4d5d8);
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Semantics(
        selected: active,
        button: true,
        label: expanded ? null : item.$2,
        child: Tooltip(
          message: '${item.$2}  $key',
          excludeFromSemantics: true,
          child: Material(
            color: active ? const Color(0xff3b3a37) : Colors.transparent,
            borderRadius: BorderRadius.circular(10),
            child: InkWell(
              borderRadius: BorderRadius.circular(10),
              onTap: () => select(i),
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 11),
                child: Row(
                    mainAxisAlignment: expanded
                        ? MainAxisAlignment.start
                        : MainAxisAlignment.center,
                    children: [
                      if (expanded) ...[
                        Container(
                            width: 3,
                            height: 18,
                            decoration: BoxDecoration(
                                color: active
                                    ? const Color(0xffd7bb7b)
                                    : Colors.transparent,
                                borderRadius: BorderRadius.circular(2))),
                        const SizedBox(width: 11),
                      ],
                      Icon(item.$1, size: 22, color: color),
                      if (expanded) ...[
                        const SizedBox(width: 14),
                        Expanded(
                            child: Text(item.$2,
                                style: TextStyle(
                                    fontSize: 15,
                                    fontWeight: active
                                        ? FontWeight.w600
                                        : FontWeight.w400,
                                    color: color))),
                        ExcludeSemantics(
                            child: Text(key,
                                textScaler: TextScaler.noScaling,
                                style: TextStyle(fontSize: 11, color: color))),
                        const SizedBox(width: 14),
                      ],
                    ]),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
