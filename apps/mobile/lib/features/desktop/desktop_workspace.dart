// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/resource.dart';
import '../../core/widgets.dart' show VisibleWorkspace;
import '../decision/decision_page.dart';
import 'desktop_model.dart';
import 'desktop_reader.dart';
import 'desktop_search.dart';

/// 对接 Shell 已有的一级决策入口。窄窗启动时 DecisionDesk 并未挂载，
/// 仍由同一个工作区接收快捷键。只取显式提供的仓储，不读取其它页的
/// State、缓存或权限。没有决策入口的宿主保留基础导航。
abstract interface class DesktopSource {
  Repository get repository;
}

/// Shell 在每个一级页外包一层 VisibleWorkspace。即使决策页暂不可见，
/// 也要保留它的仓储供全局搜索使用；active 只控制自动刷新，不控制挂载。
({Repository repository, bool active})? desktopDecision(Widget content) {
  final pages = content is IndexedStack ? content.children : [content];
  for (final (i, child) in pages.indexed) {
    final page = child is VisibleWorkspace ? child.child : child;
    final active = child is VisibleWorkspace
        ? child.active
        : content is! IndexedStack || content.index == i;
    if (page is DecisionPage) {
      return (repository: page.repository, active: active);
    }
    if (page is DesktopSource) {
      return (repository: (page as DesktopSource).repository, active: active);
    }
  }
  return null;
}

class DesktopWorkspace extends StatefulWidget {
  final Repository repository;
  final bool decisionActive;
  final WidgetBuilder builder;

  const DesktopWorkspace(
      {super.key,
      required this.repository,
      this.decisionActive = true,
      required this.builder});

  @override
  State<DesktopWorkspace> createState() => _DesktopWorkspaceState();
}

class _DesktopWorkspaceState extends State<DesktopWorkspace>
    with WidgetsBindingObserver {
  late DesktopSession session;

  void connect() {
    session = DesktopSession(widget.repository,
        readClock: WidgetsBinding.instance.samplingClock.now);
    session.history.load();
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    connect();
  }

  @override
  void didUpdateWidget(DesktopWorkspace oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.repository, widget.repository)) {
      session.close();
      connect();
    } else if (!oldWidget.decisionActive && widget.decisionActive) {
      // 等一级页切换完成，再判断路由是否仍在前台。尺寸变化不触发读取。
      WidgetsBinding.instance.addPostFrameCallback((_) => _refreshVisible());
    }
  }

  void _refreshVisible() {
    if (!mounted ||
        !widget.decisionActive ||
        WidgetsBinding.instance.lifecycleState != AppLifecycleState.resumed ||
        ModalRoute.isCurrentOf(context) != true) {
      return;
    }
    session.history.refreshIfStale();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) _refreshVisible();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    session.close();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => DesktopScope(
      // 同一 Shell 换仓储时，同时卸载决策页持有的私有草稿和选择。
      // 窗口大小和一级页签不参与 key，普通缩放继续复用原子树。
      key: ObjectKey(session),
      session: session,
      child: Builder(builder: widget.builder));
}

class DesktopScope extends InheritedWidget {
  final DesktopSession session;
  const DesktopScope({super.key, required this.session, required super.child});

  static DesktopScope? of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<DesktopScope>();

  @override
  bool updateShouldNotify(DesktopScope oldWidget) =>
      oldWidget.session != session;

  Future<void> search(BuildContext context, {DeskKind? kind}) async {
    if (!session.active || ModalRoute.isCurrentOf(context) == false) return;
    // 搜索期间跨越断点可能卸载原按钮，仍使用打开弹层的同一条路由。
    final origin = ModalRoute.of(context);
    final navigator = Navigator.of(context);
    final entry = await showDialog<DeskEntry>(
      context: context,
      builder: (_) => DesktopSearch(session: session, initial: kind),
    );
    if (entry != null &&
        navigator.mounted &&
        origin?.isCurrent != false &&
        session.active) {
      _push(navigator, entry);
    }
  }

  void open(BuildContext context, DeskEntry entry) {
    if (!session.active || ModalRoute.isCurrentOf(context) == false) return;
    _push(Navigator.of(context), entry);
  }

  void _push(NavigatorState navigator, DeskEntry entry) {
    navigator.push(MaterialPageRoute<void>(
        builder: (_) => ListenableBuilder(
            listenable: session,
            builder: (context, _) {
              if (!session.active) {
                return Scaffold(
                    appBar: AppBar(),
                    body: const Center(child: Text(deskExpired)));
              }
              if (entry.kind == DeskKind.conversation) {
                return ConversationPage(
                    repository: session.repository, id: entry.id);
              }
              return DesktopReader(session: session, entry: entry);
            })));
  }
}
