// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'release_model.dart';
import 'release_notes_page.dart';

class ReleaseScope extends InheritedWidget {
  final ReleaseModel model;
  const ReleaseScope({super.key, required this.model, required super.child});
  static ReleaseModel? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<ReleaseScope>()?.model;
  @override
  bool updateShouldNotify(ReleaseScope oldWidget) => model != oldWidget.model;
}

/// 生命周期只传达检查意图；节流、配置/版本判断与链接权限全部在Model。
/// API地址从安全会话恢复后才检查，后台不主动轮询，不请求通知权限。
class ReleaseMonitor extends StatefulWidget {
  final ReleaseModel model;
  final Session session;
  final Widget child;
  final GlobalKey<NavigatorState> navigatorKey;
  const ReleaseMonitor({
    super.key,
    required this.model,
    required this.session,
    required this.child,
    required this.navigatorKey,
  });
  @override
  State<ReleaseMonitor> createState() => _ReleaseMonitorState();
}

class _ReleaseMonitorState extends State<ReleaseMonitor>
    with WidgetsBindingObserver {
  String? _lastPrompted;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    widget.model.addListener(prompt);
    widget.session.addListener(check);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) check();
    });
  }

  void prompt() {
    final offer = widget.model.offer;
    if (!widget.model.shouldPrompt || offer == null || widget.model.checking) {
      return;
    }
    final key = '${offer.latestBuild}/${offer.status}/${offer.url}';
    if (_lastPrompted == key) return;
    _lastPrompted = key;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final context = widget.navigatorKey.currentState?.overlay?.context;
      if (mounted && context != null && widget.model.shouldPrompt) {
        showDialog<void>(
          context: context,
          builder: (_) => ReleasePrompt(model: widget.model),
        );
      }
    });
  }

  void check() {
    if (widget.session.ready &&
        widget.session.api.dio.options.baseUrl.isNotEmpty) {
      widget.model.check();
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) check();
  }

  @override
  void dispose() {
    widget.model.removeListener(prompt);
    widget.session.removeListener(check);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => widget.child;
}

/// 提示不是最低版本访问拦截。required也可继续使用；无合法链接不会创建提示。
class ReleasePrompt extends StatelessWidget {
  final ReleaseModel model;
  const ReleasePrompt({super.key, required this.model});
  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: model,
    builder: (c, _) {
      final offer = model.offer;
      return AlertDialog(
        title: Text(offer?.status == 'required' ? '建议尽快更新' : '发现新版本'),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (offer != null) ...[
                Text(
                  '企小帮 ${offer.version}',
                  style: Theme.of(c).textTheme.titleLarge,
                ),
                const SizedBox(height: 12),
                SelectableText(offer.notes),
              ],
              const SizedBox(height: 12),
              Text(model.message),
              const SizedBox(height: 12),
              const Text('将打开当前发行渠道，请按页面提示操作。安装后重新打开应用核对版本'),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () {
              model.dismiss();
              Navigator.pop(c);
            },
            child: Text(offer?.status == 'optional' ? '稍后再说' : '继续使用'),
          ),
          FilledButton(
            onPressed: model.opening || offer == null ? null : model.open,
            child: const Text('前往更新页面'),
          ),
        ],
      );
    },
  );
}

bool get supportsInstallCheck =>
    !kIsWeb &&
    (defaultTargetPlatform == TargetPlatform.android ||
        defaultTargetPlatform == TargetPlatform.iOS);

String get releaseHint => supportsInstallCheck
    ? '查看安装版本并检查更新'
    : kIsWeb
        ? '查看网页版更新日志；保存编辑后刷新页面获取更新。'
        : '查看桌面版更新日志；请通过原安装渠道检查更新。';

class ReleasePage extends StatefulWidget {
  final ReleaseModel model;
  final bool ownsModel;
  const ReleasePage({super.key, required this.model, this.ownsModel = false});
  @override
  State<ReleasePage> createState() => _ReleasePageState();
}

class _ReleasePageState extends State<ReleasePage> {
  @override
  void initState() {
    super.initState();
    if (supportsInstallCheck) widget.model.check(force: true);
  }

  @override
  void dispose() {
    if (widget.ownsModel) widget.model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: widget.model,
    builder: (c, _) {
      final model = widget.model;
      final info = model.installed;
      // 桌面与浏览器读取同一日志服务；移动安装渠道检查仍由原模型负责。
      return Scaffold(
        appBar: AppBar(title: const Text('版本与更新')),
        body: ReleaseNotesView(
          repository: ReleaseNotesRepository(model.repository.baseUrl),
          updateHeader: supportsInstallCheck
              ? Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    if (info != null)
                      Text('当前版本 ${info.version}（构建 ${info.build}）'),
                    if (model.checking) const LinearProgressIndicator(),
                    Text(model.message),
                    TextButton.icon(
                      onPressed: model.checking
                          ? null
                          : () => model.check(force: true),
                      icon: const Icon(Icons.refresh),
                      label: const Text('检查更新'),
                    ),
                    if (model.offer != null && !model.dismissed) ...[
                      Text(
                        '新版本 ${model.offer!.version}',
                        style: Theme.of(c).textTheme.titleLarge,
                      ),
                      const SizedBox(height: 12),
                      SelectableText(model.offer!.notes),
                      const SizedBox(height: 16),
                      OutlinedButton.icon(
                        onPressed: model.opening ? null : model.open,
                        icon: const Icon(Icons.open_in_new),
                        label: const Text('前往更新页面'),
                      ),
                      if (model.offer!.status == 'optional')
                        TextButton(
                          onPressed: model.dismiss,
                          child: const Text('稍后再说'),
                        ),
                      const Text('将打开当前发行渠道，请按页面提示操作。安装后重新打开应用核对版本'),
                    ],
                  ],
                )
              : Text(releaseHint),
        ),
      );
    },
  );
}
