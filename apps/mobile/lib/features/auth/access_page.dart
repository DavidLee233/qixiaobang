// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/widgets.dart';
import 'contact_page.dart';
import 'channel_page.dart';

class AccountAccessTile extends StatelessWidget {
  final Session session;
  const AccountAccessTile({super.key, required this.session});
  @override
  Widget build(BuildContext context) => ListTile(
      leading: const Icon(Icons.shield_outlined),
      title: const Text('账号与安全'),
      subtitle: const Text('登录设备、手机号与邮箱'),
      trailing: const Icon(Icons.chevron_right),
      onTap: () => Navigator.push(
          context,
          MaterialPageRoute<void>(
              builder: (_) => AccessPage(session: session))));
}

class AccessPage extends StatefulWidget {
  final Session session;
  const AccessPage({super.key, required this.session});
  @override
  State<AccessPage> createState() => _AccessState();
}

class _AccessState extends State<AccessPage> {
  Json? contacts, devices;
  bool operatorAccess = false, busy = false, loading = false;
  int _loadVersion = 0;
  final _loadErrors = <String>[];
  Object? error;
  Session get session => widget.session;
  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    final token = session.api.token;
    final version = ++_loadVersion;
    bool current() =>
        mounted && version == _loadVersion && session.api.token == token;
    setState(() {
      busy = false;
      loading = true;
      error = null;
      _loadErrors.clear();
      devices = null;
      contacts = null;
      operatorAccess = false;
    });

    // 各块独立展示，权限查询慢或失败时仍可管理自己的设备和联系方式。
    // 绑定或退出设备会触发新一轮读取，丢弃旧响应，避免恢复过期权限。
    Future<void> read(
        String path, String label, void Function(Json) apply) async {
      try {
        final data = await session.api.call('GET', path);
        if (current()) setState(() => apply(Json.from(data as Map)));
      } catch (e) {
        if (!current()) return;
        final failure = ApiFailure('$label加载失败，请刷新重试。',
            requestId: e is ApiFailure ? e.requestId : null);
        setState(() => _loadErrors.add(failure.toString()));
      }
    }

    await Future.wait([
      read('/auth/devices', '设备列表', (data) => devices = data),
      read('/auth/contacts', '登录方式', (data) => contacts = data),
      read('/admin/model-access', '权限信息',
          (data) => operatorAccess = data['is_platform_admin'] == true),
    ]);
    if (mounted && version == _loadVersion) setState(() => loading = false);
  }

  Future<void> exit({String? id, bool all = false}) async {
    if (!await confirm(
            context,
            id != null
                ? '退出这台设备？'
                : all
                    ? '退出全部设备？'
                    : '退出本机？',
            id != null
                ? '对方将无法继续访问此账号。您可以在新设备上重新登录。'
                : '退出后需要重新登录，已保存的云端资料会保留。') ||
        !mounted) {
      return;
    }
    setState(() {
      busy = true;
      error = null;
    });
    try {
      if (id != null) {
        await session.api.call('POST', '/auth/devices/$id/revoke');
        if (mounted) await load();
      } else {
        await session.logout(all: all);
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          busy = false;
          error = e;
        });
      }
    }
  }

  String date(dynamic value) {
    final d = DateTime.tryParse('$value')?.toLocal();
    if (d == null) return '时间未知';
    return d.toString().substring(0, 16);
  }

  @override
  Widget build(BuildContext context) {
    final rows = devices?['items'] as List? ?? [];
    return Scaffold(
        appBar: AppBar(title: const Text('账号与安全'), actions: [
          IconButton(
              tooltip: '刷新',
              onPressed: busy || loading ? null : load,
              icon: const Icon(Icons.refresh))
        ]),
        body: Center(
            child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 620),
                child: ListView(padding: const EdgeInsets.all(18), children: [
                  if (busy || loading) const LinearProgressIndicator(),
                  for (final message in _loadErrors)
                    Text(message,
                        style: TextStyle(
                            color: Theme.of(context).colorScheme.error)),
                  if (error != null)
                    Text('$error',
                        style: TextStyle(
                            color: Theme.of(context).colorScheme.error)),
                  if (devices != null) ...[
                    Card(
                        color: const Color(0xff24272d),
                        child: Padding(
                            padding: const EdgeInsets.all(22),
                            child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  const Text('已登录设备',
                                      style:
                                          TextStyle(color: Color(0xffe5c995))),
                                  Text(
                                      '${rows.length} / ${devices!['limit']} 台',
                                      style: const TextStyle(
                                          fontSize: 30,
                                          color: Colors.white,
                                          fontWeight: FontWeight.w600)),
                                  const SizedBox(height: 8),
                                  const Text(
                                      '普通账号最多 3 台，有效订阅账号最多 10 台。名额已满时，请先退出一台设备。',
                                      style: TextStyle(
                                          color: Colors.white70, height: 1.55))
                                ]))),
                    for (final d in rows)
                      ListTile(
                          contentPadding: EdgeInsets.zero,
                          leading: Icon(d['current'] == true
                              ? Icons.verified_user_outlined
                              : Icons.devices_outlined),
                          title: Text(
                              "${d['device_name']}${d['current'] == true ? ' · 本机' : ''}"),
                          subtitle: Text("最近登录或刷新\n${date(d['last_active'])}"),
                          trailing: TextButton(
                              onPressed: busy
                                  ? null
                                  : () => exit(
                                      id: d['current'] == true
                                          ? null
                                          : d['id'] as String),
                              child: const Text('退出'))),
                    const Divider(),
                  ],
                  if (contacts != null) ...[
                    const SizedBox(height: 16),
                    Text('登录方式',
                        style: Theme.of(context).textTheme.titleMedium),
                    const Text('绑定后可用任一方式访问同一账号的资料和记录。'),
                    for (final phone in [true, false])
                      Builder(builder: (_) {
                        final channel = phone ? 'phone' : 'email',
                            value = contacts?[channel];
                        return ListTile(
                            contentPadding: EdgeInsets.zero,
                            leading: Icon(phone
                                ? Icons.phone_android
                                : Icons.mail_outline),
                            title: Text(phone ? '手机号' : '邮箱'),
                            subtitle: Text(value?.toString() ?? '未绑定'),
                            trailing: value != null
                                ? const Icon(Icons.check_circle_outline)
                                : TextButton(
                                    onPressed: busy
                                        ? null
                                        : () async {
                                            final changed =
                                                await Navigator.push<bool>(
                                                    context,
                                                    MaterialPageRoute(
                                                        builder: (_) =>
                                                            ContactPage(
                                                                session:
                                                                    session,
                                                                mode: 'bind',
                                                                channel:
                                                                    channel)));
                                            if (changed == true && mounted) {
                                              await load();
                                            }
                                          },
                                    child: const Text('绑定')));
                      }),
                  ],
                  if (operatorAccess)
                    ListTile(
                        contentPadding: EdgeInsets.zero,
                        leading:
                            const Icon(Icons.admin_panel_settings_outlined),
                        title: const Text('验证码服务管理'),
                        trailing: const Icon(Icons.chevron_right),
                        onTap: () => Navigator.push(
                            context,
                            MaterialPageRoute<void>(
                                builder: (_) =>
                                    ChannelPage(session: session)))),
                  const SizedBox(height: 18),
                  OutlinedButton(
                      onPressed: busy ? null : () => exit(all: true),
                      child: const Text('退出全部设备')),
                ]))));
  }
}
