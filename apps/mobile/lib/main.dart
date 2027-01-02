// SDK 3.50 的迁移提示不影响标准 Material 兼容入口；保持官方 Flutter API。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'core/api.dart';
import 'core/web_coordination.dart';
import 'core/resource.dart';
import 'core/widgets.dart';
import 'core/app_theme.dart';
import 'core/workspace_frame.dart';
import 'features/releases/release_model.dart';
import 'features/releases/release_page.dart';
import 'features/account/account_page.dart';
import 'features/auth/contact_page.dart';
import 'features/commerce/commerce_pages.dart';
import 'features/commerce/commerce_repository.dart';
import 'features/decision/decision_page.dart';
import 'features/memory/memory_page.dart';
import 'features/tasks/tasks_page.dart';
import 'features/notifications/notification_receipts.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  LicenseRegistry.addLicense(() async* {
    for (final name in ['notosanssc', 'notoserifsc']) {
      yield LicenseEntryWithLineBreaks(['Noto SC / QXB subset'],
          await rootBundle.loadString('assets/fonts/$name-OFL.txt'));
    }
  });
  final session = kIsWeb
      ? WebSession(Uri.base, SecureVault(), browserCoordination())
      : Session(
          Api(const String.fromEnvironment('API_BASE_URL')), SecureVault());
  session.addListener(() {
    if (session.identity == null) {
      navigatorKey.currentState?.popUntil((route) => route.isFirst);
    }
  });
  runApp(QixiaobangApp(session: session));
  session.restore();
}

final navigatorKey = GlobalKey<NavigatorState>();

class QixiaobangApp extends StatefulWidget {
  final Session session;
  final ReleaseModel? releaseModel;
  const QixiaobangApp({super.key, required this.session, this.releaseModel});
  @override
  State<QixiaobangApp> createState() => _QixiaobangAppState();
}

class _QixiaobangAppState extends State<QixiaobangApp> {
  late NotificationReceipts notificationReceipts;
  late final updates = widget.releaseModel ??
      ReleaseModel(
          ReleaseRepository(() => widget.session.api.dio.options.baseUrl));
  @override
  void initState() {
    super.initState();
    // 在根会话启动监听；不依赖用户是否打开通知记录页。
    notificationReceipts = NotificationReceipts(widget.session);
  }

  @override
  void didUpdateWidget(covariant QixiaobangApp oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.session, widget.session)) {
      notificationReceipts.dispose();
      notificationReceipts = NotificationReceipts(widget.session);
    }
  }

  @override
  void dispose() {
    notificationReceipts.dispose();
    if (widget.releaseModel == null) updates.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ReleaseScope(
      model: updates,
      child: MaterialApp(
        navigatorKey: navigatorKey,
        title: '企小帮',
        debugShowCheckedModeBanner: false,
        theme: appTheme(),
        builder: (c, child) => ReleaseMonitor(
            model: updates,
            session: widget.session,
            navigatorKey: navigatorKey,
            child: child ?? const SizedBox()),
        home: ListenableBuilder(
            listenable: widget.session,
            builder: (c, _) => !widget.session.ready
                ? const Scaffold(
                    body: Center(child: CircularProgressIndicator()))
                : widget.session.identity == null
                    ? LoginPage(session: widget.session)
                    : Shell(
                        key: widget.session is WebSession
                            ? ObjectKey(widget.session.api)
                            : ValueKey(widget.session.identity!['user_id']),
                        session: widget.session)),
      ));
}

class LoginPage extends StatefulWidget {
  final Session session;
  const LoginPage({super.key, required this.session});
  @override
  State<LoginPage> createState() => _LoginState();
}

class _LoginState extends State<LoginPage> {
  final form = GlobalKey<FormState>();
  final username = TextEditingController(), password = TextEditingController();
  late final endpoint =
      TextEditingController(text: widget.session.api.dio.options.baseUrl);
  bool busy = false;
  Object? error;
  bool get web => widget.session is WebSession;
  bool get blocked =>
      widget.session.storageUnavailable ||
      (web && widget.session.api.dio.options.baseUrl.isEmpty);
  // 三种登录入口共用相同地址规则，明文连接仅用于本机和模拟器调试。
  String? endpointError(String? value) {
    final uri = Uri.tryParse(value?.trim() ?? '');
    if (uri == null ||
        uri.host.isEmpty ||
        !uri.path.endsWith('/api/v1') ||
        uri.userInfo.isNotEmpty ||
        uri.hasQuery ||
        uri.hasFragment ||
        !(uri.scheme == 'https' ||
            (uri.scheme == 'http' &&
                ['127.0.0.1', 'localhost', '10.0.2.2'].contains(uri.host)))) {
      return '请填写以 /api/v1 结尾的 HTTPS 地址或本机调试地址';
    }
    return null;
  }

  bool selectEndpoint() {
    if (web) return !blocked;
    final issue = endpointError(endpoint.text);
    if (issue != null) {
      setState(() => error = ApiFailure(issue));
      return false;
    }
    widget.session.api.dio.options.baseUrl = endpoint.text.trim();
    return true;
  }

  Future<void> openContact(String mode) async {
    if (widget.session.storageUnavailable || !selectEndpoint()) return;
    await Navigator.push<void>(
        context,
        MaterialPageRoute(
            builder: (_) => ContactPage(session: widget.session, mode: mode)));
  }

  @override
  void dispose() {
    endpoint.dispose();
    username.dispose();
    password.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        body: SafeArea(
          child: Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 480),
              child: Form(
                key: form,
                child: ListView(
                  shrinkWrap: true,
                  padding: const EdgeInsets.all(24),
                  children: [
                    const Center(
                        child: DecoratedBox(
                            decoration: BoxDecoration(
                                color: Color(0xff24272d),
                                borderRadius: BorderRadius.only(
                                    topLeft: Radius.circular(18),
                                    bottomRight: Radius.circular(18),
                                    topRight: Radius.circular(6),
                                    bottomLeft: Radius.circular(6))),
                            child: Padding(
                                padding: EdgeInsets.symmetric(
                                    horizontal: 14, vertical: 6),
                                child: Text('企',
                                    style: TextStyle(
                                        fontFamily: 'QxbSerif',
                                        fontSize: 32,
                                        color: Color(0xffe5c995)))))),
                    const SizedBox(height: 20),
                    const Text(
                      '企小帮',
                      textAlign: TextAlign.center,
                      style:
                          TextStyle(fontSize: 36, fontWeight: FontWeight.bold),
                    ),
                    const Text('登录企业工作区', textAlign: TextAlign.center),
                    if (widget.session.logoutNotice != null)
                      Padding(
                        padding: const EdgeInsets.only(top: 12),
                        child: Text(widget.session.logoutNotice!,
                            style: TextStyle(
                                color: Theme.of(context).colorScheme.error)),
                      ),
                    if (web && blocked)
                      Text(
                          widget.session.storageUnavailable
                              ? '浏览器安全存储或跨标签锁不可用，请检查设置后刷新页面。'
                              : '请使用 HTTPS 或本机回环地址打开工作区。',
                          textAlign: TextAlign.center)
                    else if (widget.session.storageUnavailable)
                      const Text('系统安全存储不可用，请解锁后重新打开应用。',
                          textAlign: TextAlign.center),
                    const SizedBox(height: 32),
                    if (!web &&
                        const String.fromEnvironment('API_BASE_URL').isEmpty)
                      TextFormField(
                          controller: endpoint,
                          decoration: const InputDecoration(
                              labelText: '工作区服务地址',
                              hintText: 'https://企业域名/api/v1'),
                          validator: endpointError),
                    const SizedBox(height: 16),
                    TextFormField(
                      controller: username,
                      autofillHints: const [AutofillHints.username],
                      decoration: const InputDecoration(labelText: '用户名'),
                      validator: (v) {
                        final length = (v ?? '').trim().runes.length;
                        if (length == 0) return '请输入账号';
                        if (length < 3 || length > 100) return '账号需为 3–100 个字符';
                        return null;
                      },
                    ),
                    const SizedBox(height: 16),
                    TextFormField(
                      controller: password,
                      obscureText: true,
                      autofillHints: const [AutofillHints.password],
                      decoration: const InputDecoration(labelText: '密码'),
                      validator: (v) {
                        // 与登录接口 DTO 一致；密码原样提交，不去掉首尾空格。
                        final length = (v ?? '').runes.length;
                        if (length == 0) return '请输入密码';
                        if (length < 10 || length > 256) {
                          return '密码需为 10–256 个字符';
                        }
                        return null;
                      },
                    ),
                    const SizedBox(height: 20),
                    if (error != null) Text('$error'),
                    FilledButton(
                      onPressed: busy || blocked
                          ? null
                          : () async {
                              if (!form.currentState!.validate() ||
                                  !selectEndpoint()) {
                                return;
                              }
                              setState(() {
                                busy = true;
                                error = null;
                              });
                              try {
                                await widget.session.login(
                                  username.text.trim(),
                                  password.text,
                                );
                                password.clear();
                              } catch (e) {
                                if (mounted) setState(() => error = e);
                              } finally {
                                if (mounted) setState(() => busy = false);
                              }
                            },
                      child: Text(busy ? '登录中…' : '登录'),
                    ),
                    const SizedBox(height: 12),
                    OutlinedButton.icon(
                        onPressed:
                            busy || blocked ? null : () => openContact('login'),
                        icon: const Icon(Icons.alternate_email),
                        label: const Text('手机号或邮箱登录')),
                    Wrap(alignment: WrapAlignment.center, children: [
                      TextButton(
                          onPressed: busy || blocked
                              ? null
                              : () => openContact('register'),
                          child: const Text('注册账号')),
                      TextButton(
                          onPressed: busy || blocked
                              ? null
                              : () => openContact('reset'),
                          child: const Text('忘记密码')),
                    ]),
                    TextButton(
                        onPressed: busy || blocked
                            ? null
                            : () async {
                                if (!selectEndpoint()) return;
                                await Navigator.push(
                                    context,
                                    MaterialPageRoute<bool>(
                                        builder: (_) => FieldsPage(
                                            title: '接受内测邀请',
                                            fields: const {
                                              'invite_token': '邀请令牌',
                                              'username': '账号（至少3字符）',
                                              'password': '密码（至少10字符）'
                                            },
                                            notice:
                                                '注册成功后自动登录。可在「我的 → 账号与安全」绑定手机和邮箱。',
                                            submit: (v) async {
                                              await widget.session.signIn(
                                                  '/auth/invitations/accept',
                                                  v);
                                            })));
                              },
                        child: const Text('使用企业邀请码注册用户名')),
                  ],
                ),
              ),
            ),
          ),
        ),
      );
}

class Shell extends StatefulWidget {
  final Session session;
  const Shell({super.key, required this.session});
  @override
  State<Shell> createState() => _ShellState();
}

class _ShellState extends State<Shell> {
  int index = 0;
  late final r = Repository(widget.session.api);
  late final pages = <Widget>[
    DecisionPage(
      repository: r,
      admin: widget.session.identity?['role'] == 'admin',
      canManageCompanyKnowledge: widget.session.identity?['role'] == 'admin',
      attachments: () => Navigator.push(
        context,
        MaterialPageRoute<void>(
          builder: (_) => FilesPage(repository: CommerceRepository(r.api)),
        ),
      ),
    ),
    TasksPage(repository: r, kind: 'meetings'),
    TasksPage(repository: r, kind: 'reports'),
    MemoryPage(
        repository: r, admin: widget.session.identity?['role'] == 'admin'),
    AccountPage(repository: r, session: widget.session),
  ];
  @override
  Widget build(BuildContext context) => PopScope(
        canPop: index == 0,
        onPopInvokedWithResult: (didPop, result) {
          if (!didPop) setState(() => index = 0);
        },
        child: WorkspaceFrame(
          index: index,
          select: (v) => setState(() => index = v),
          content: IndexedStack(index: index, children: [
            for (final (i, page) in pages.indexed)
              // 会议和报告页的仓储冻结令牌。轮换后仅重建这两个入口，
              // 保留当前导航位置及决策页未发送的输入。
              VisibleWorkspace(
                  active: i == index,
                  child: widget.session is WebSession && page is TasksPage
                      ? KeyedSubtree(
                          key: ObjectKey(widget.session.identity), child: page)
                      : page),
          ]),
        ),
      );
}
