// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';
import '../../core/native_notifications.dart';
import '../tasks/task_create_page.dart' show TaskResultView;
import '../notifications/notification_push_page.dart';

/// 通知及其任务结果每次读取都依赖服务端重新授权，不能沿用上次成功的正文。
/// 仅收紧本切片的缓存行为，不改变其它资源页；分页、筛选和请求代次仍由
/// ResourceModel 管理。失败时保留错误及重试入口，但清空旧列表/详情/结果。
class _NotificationResourceModel extends ResourceModel {
  final String? expectedId;
  final String? _token;
  final String _baseUrl;
  @override
  bool get recheckOnResume => true;
  _NotificationResourceModel(super.repository, super.path, {this.expectedId})
      : _token = repository.api.token,
        _baseUrl = repository.api.dio.options.baseUrl;

  bool get sessionCurrent =>
      repository.api.token == _token &&
      repository.api.dio.options.baseUrl == _baseUrl;

  void _forgetSession() {
    data = null;
    error = ApiFailure('账号或服务地址已变化，请返回后重新打开');
    signal();
  }

  @override
  Future<void> load({Json? filter}) async {
    data = null;
    // 绑定打开页时的会话和服务地址，防止迟到响应进入切换后的账号/环境。
    // 任务详情同样使用此模型，刷新失败或身份变化都不得保留旧成果。
    if (!sessionCurrent) {
      _forgetSession();
      return;
    }
    await super.load(filter: filter);
    if (!sessionCurrent) {
      _forgetSession();
      return;
    }
    if (!loading &&
        error == null &&
        expectedId != null &&
        (data is! Map || data['id'] != expectedId)) {
      data = null;
      error = ApiFailure('未能确认当前记录，请刷新后重试');
      signal();
    }
  }
}

// Repository 已将带 version 的 workspace data 展平。失效优先于阅读状态，
// 不从旧 task_id、标题或正文推断权限；缺少明确 available=true 时关闭操作。
bool _notificationCancelled(Json row) =>
    row['status'] == 'cancelled' || row['available'] == false;
bool _notificationAvailable(Json row) =>
    row['status'] == 'active' && row['available'] == true;
String _notificationTitle(Json row) =>
    _notificationCancelled(row) ? '情报提醒已失效'
        : _notificationAvailable(row) ? '${row['title'] ?? '通知'}' : '通知';
String _notificationState(Json row) => _notificationCancelled(row)
    ? '已失效'
    : !_notificationAvailable(row)
        ? '状态待确认'
        : row['read_at'] == null
            ? '未读'
            : '已读';

class NotificationsPage extends StatefulWidget {
  final Repository repository;
  const NotificationsPage({super.key, required this.repository});
  @override
  State<NotificationsPage> createState() => _NotificationsState();
}

class _NotificationsState extends State<NotificationsPage> {
  bool unread = false;
  late final model =
      _NotificationResourceModel(widget.repository, '/notifications');
  @override
  Widget build(BuildContext context) => DataPage(
      title: '通知记录',
      model: model,
      actions: [
        IconButton(
            tooltip: '通知设备',
            icon: const Icon(Icons.devices),
            onPressed: () {
              if (!model.sessionCurrent) {
                model.load();
                return;
              }
              Navigator.push(
                  context,
                  MaterialPageRoute<void>(
                      builder: (_) =>
                          NotificationPushPage(repository: widget.repository)));
            })
      ],
      content: (c, m) => Column(children: [
            SwitchListTile(
                title: const Text('仅看未读'),
                value: unread,
                onChanged: (value) {
                  setState(() => unread = value);
                  m.load(filter: {'unread': value});
                }),
            if (rows(m.data).isEmpty)
              const Padding(padding: EdgeInsets.all(24), child: Text('暂无通知记录')),
            for (final row in rows(m.data))
              Card(
                  child: ListTile(
                      leading: Icon(_notificationCancelled(row)
                          ? Icons.notifications_off_outlined
                          : !_notificationAvailable(row)
                              ? Icons.help_outline
                              : row['read_at'] == null
                                  ? Icons.mark_email_unread_outlined
                                  : Icons.drafts_outlined),
                      title: Text(_notificationTitle(row)),
                      subtitle: Text(_notificationState(row)),
                      onTap: () async {
                        await Navigator.push(
                            c,
                            MaterialPageRoute<void>(
                                builder: (_) => NotificationDetail(
                                    repository: widget.repository,
                                    id: '${row['id']}')));
                        // 原模型持有 unread 和 page；返回只重读，不重置筛选。
                        if (c.mounted) await m.load();
                      }))
          ]));
}

class NotificationDetail extends StatefulWidget {
  final Repository repository;
  final String id;
  const NotificationDetail(
      {super.key, required this.repository, required this.id});
  @override
  State<NotificationDetail> createState() => _NotificationDetailState();
}

class _NotificationDetailState extends State<NotificationDetail> {
  late final model = _NotificationResourceModel(
      widget.repository, '/notifications/${widget.id}',
      expectedId: widget.id);
  bool busy = false;

  /// 用户操作必须重新 GET，不能把列表/详情缓存当作原任务授权证明。
  /// 账号切换或离页后，迟到响应不再用于本地通知或打开任务。
  Future<bool> _verify(String? token) async {
    if (!mounted) return false;
    if (widget.repository.api.token != token || !model.sessionCurrent) {
      model.data = null;
      model.error = ApiFailure('账号或服务地址已变化，请返回后重新打开');
      model.signal();
      return false;
    }
    await model.load();
    if (!mounted) return false;
    if (widget.repository.api.token != token || !model.sessionCurrent) {
      model.data = null;
      model.error = ApiFailure('账号或服务地址已变化，请返回后重新打开');
      model.signal();
      return false;
    }
    return model.error == null &&
        model.data is Map &&
        model.data['id'] == widget.id &&
        _notificationAvailable(Map<String, dynamic>.from(model.data as Map));
  }

  Future<void> _act(Future<void> Function(String? token) action) async {
    if (busy) return;
    setState(() => busy = true);
    final token = widget.repository.api.token;
    try {
      await action(token);
    } catch (e) {
      // 标记的最终授权由 POST 决定。包括 409 在内的失败都不乐观标记、
      // 不自动重放；再 GET 取得失效投影，GET 也失败时仍不显示旧内容。
      if (mounted && widget.repository.api.token == token) {
        await model.load();
        if (mounted) {
          inform(context,
              e is ApiFailure && e.status == 409 ? '提醒已失效或状态已变化，无法标记已读' : '$e');
        }
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => DataPage(
      title: '通知详情',
      model: model,
      content: (c, m) {
        final row = Map<String, dynamic>.from(m.data as Map);
        final available = _notificationAvailable(row);
        final cancelled = _notificationCancelled(row);
        final intelligence =
            row['kind'] == 'intelligence' || row['task_id'] != null;
        return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(_notificationTitle(row),
                  style: Theme.of(c).textTheme.titleLarge),
              Text('状态：${_notificationState(row)}'),
              if (row['read_at'] != null) Text('阅读时间：${row['read_at']}'),
              OutlinedButton.icon(
                  icon: const Icon(Icons.local_shipping_outlined),
                  label: const Text('查看投递状态'),
                  onPressed: busy || !available || m.loading || m.saving
                      ? null
                      : () => _act((token) async {
                            if (!await _verify(token) || !c.mounted) return;
                            await Navigator.push(
                                c,
                                MaterialPageRoute<void>(
                                    builder: (_) => NotificationPushPage(
                                        repository: widget.repository,
                                        notificationId: widget.id)));
                          })),
              if (cancelled)
                const Text('来源或授权已变化，此提醒已失效，无法查看结果、标记已读或显示本地提醒。')
              else if (!available)
                const Text('暂时无法确认提醒是否可用，请刷新后重试。')
              else if (intelligence)
                const Text('提醒中不保存正文摘要，请打开任务查看当前有权读取的真实结果。'),
              // 保留普通通知原有正文功能，仅以安全文本展示。情报通知即便
              // 夹带 content/summary 也不展示；其正文只能由任务 GET 独立验权。
              if (available && !intelligence && row['content'] is String)
                SelectableText(row['content'] as String),
              if (available &&
                  row['task_id'] is String &&
                  (row['task_id'] as String).isNotEmpty)
                FilledButton.icon(
                  icon: const Icon(Icons.open_in_new),
                  label: const Text('查看情报结果'),
                  onPressed: busy || m.loading || m.saving
                      ? null
                      : () => _act((token) async {
                            if (!await _verify(token) || !c.mounted) return;
                            // task_id 只能使用本次复核后的值；任务详情仍独立 GET 验权。
                            final taskId = model.data['task_id'];
                            if (taskId is! String || taskId.isEmpty) return;
                            // 在导航前绑定当前会话，避免 route builder 延迟执行
                            // 时用切换后的账号或服务地址请求同一个任务编号。
                            final task = intelligenceTaskDetail(
                                widget.repository, taskId);
                            await Navigator.push(c,
                                MaterialPageRoute<void>(builder: (_) => task));
                            if (mounted &&
                                widget.repository.api.token == token) {
                              await model.load();
                            }
                          }),
                ),
              if (NativeNotifications().supported)
                OutlinedButton.icon(
                  icon: const Icon(Icons.notifications_outlined),
                  label: const Text('在系统通知栏显示此提醒'),
                  onPressed: busy || !available || m.loading || m.saving
                      ? null
                      : () => _act((token) async {
                            if (!await _verify(token)) return;
                            // 只在点击后申请系统权限；权限弹窗可能持续很久，因此
                            // 真正展示前再复核一次。不写服务端投递状态或冒充云推送。
                            final shown = await NativeNotifications().show(
                                widget.id,
                                beforeShow: () => _verify(token));
                            if (c.mounted) {
                              inform(
                                  c,
                                  shown
                                      ? '已请求本机显示通用提醒（非云推送）'
                                      : '本地提醒未显示，请检查提醒状态及系统授权');
                            }
                          }),
                ),
              if (NativeNotifications().supported)
                const Text('仅在你点击时向本机申请显示提醒，不代表已接入云推送。')
              else
                const Text('当前客户端不支持系统提醒。请在站内通知记录中刷新查看。'),
              FilledButton(
                  onPressed: busy ||
                          !available ||
                          m.loading ||
                          m.saving ||
                          row['read_at'] != null
                      ? null
                      : () => _act((token) async {
                            if (!await _verify(token) ||
                                model.data['read_at'] != null) {
                              return;
                            }
                            await m.mutate(
                                'POST', '/notifications/${widget.id}/read', {});
                            if (!mounted ||
                                widget.repository.api.token != token) {
                              return;
                            }
                            await m.load();
                          }),
                  child: Text(
                      available && row['read_at'] != null ? '已读' : '标记已读')),
            ]);
      });
}

/// 通知和驾驶舱只提供定位。进入原任务时单独 GET 复核当前权限，
/// 不从提醒或聚合行合成成果，也不请求新的情报扫描。
Widget intelligenceTaskDetail(Repository repository, String id) =>
    _NotificationTaskDetail(
        model: _NotificationResourceModel(
            repository, '/tasks/${Uri.encodeComponent(id)}',
            expectedId: id));

/// 现有任务页使用 DataPage(/tasks/{id}) 和 TaskResultView，并无独立
/// TaskDetail 类。复用其只读展示；不从通知拼接结果，也不触发生成或重试。
class _NotificationTaskDetail extends StatelessWidget {
  final _NotificationResourceModel model;
  const _NotificationTaskDetail({required this.model});

  @override
  Widget build(BuildContext context) => DataPage(
      title: '任务详情',
      model: model,
      content: (c, m) =>
          Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Text('${m.data['title'] ?? '情报任务'}',
                style: Theme.of(c).textTheme.titleLarge),
            Text('状态：${const {
                  'queued': '待执行',
                  'running': '执行中',
                  'succeeded': '已完成',
                  'failed': '执行失败',
                  'blocked': '暂不可执行',
                  'cancelled': '已取消',
                }[m.data['status']] ?? '状态待确认'}'),
            if (m.data['created_at'] != null)
              Text('创建时间：${m.data['created_at']}'),
            if (m.data['updated_at'] != null)
              Text('更新时间：${m.data['updated_at']}'),
            if (m.data['status'] == 'succeeded')
              TaskResultView(result: m.data['result'])
            else
              const Text('暂无可显示的生成结果'),
          ]));
}

class FeedbackRecordsPage extends StatelessWidget {
  final Repository repository;
  const FeedbackRecordsPage({super.key, required this.repository});
  static String statusLabel(dynamic value) =>
      const {
        'submitted': '已提交',
        'resolved': '已处理',
      }[value] ??
      '状态待确认';
  @override
  Widget build(BuildContext context) => DataPage(
      title: '投诉与建议',
      model: ResourceModel(repository, '/settings/feedback'),
      content: (c, m) =>
          Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            FilledButton(
                onPressed: () async {
                  await Navigator.push(
                      c,
                      MaterialPageRoute<bool>(
                          builder: (_) => FieldsPage(
                              title: '提交反馈',
                              fields: const {'content': '反馈内容'},
                              notice: '请勿提交账号口令；需要附件时先上传并在内容中关联文件。',
                              submit: (value) async {
                                await m.mutate('POST', m.path, value);
                              })));
                  await m.load();
                },
                child: const Text('提交新反馈')),
            if (rows(m.data).isEmpty)
              const Padding(padding: EdgeInsets.all(24), child: Text('暂无反馈记录')),
            for (final row in rows(m.data))
              Card(
                  child: ListTile(
                      title: Text('${row['content'] ?? ''}'),
                      subtitle: Text(
                          '${statusLabel(row['status'])} · ${row['created_at'] ?? ''}'),
                      onTap: () => showDialog<void>(
                          context: c,
                          builder: (c) => AlertDialog(
                                  title: const Text('反馈处理记录'),
                                  content: SingleChildScrollView(
                                      child: Details({
                                    ...row,
                                    'status': statusLabel(row['status']),
                                  })),
                                  actions: [
                                    TextButton(
                                        onPressed: () => Navigator.pop(c),
                                        child: const Text('关闭'))
                                  ])))),
          ]));
}

class IntelligenceSettingsPage extends StatelessWidget {
  final Repository repository;
  const IntelligenceSettingsPage({super.key, required this.repository});
  @override
  Widget build(BuildContext context) => DataPage(
      title: '情报与记忆设置',
      model: ResourceModel(repository, '/intelligence/settings'),
      content: (c, m) =>
          _SettingsEditor(key: ValueKey(m.data['version']), model: m));
}

class _SettingsEditor extends StatefulWidget {
  final ResourceModel model;
  const _SettingsEditor({super.key, required this.model});
  @override
  State<_SettingsEditor> createState() => _SettingsEditorState();
}

class _SettingsEditorState extends State<_SettingsEditor> {
  late bool enabled = widget.model.data['enabled'] == true;
  late bool extract = widget.model.data['auto_extract'] == true;
  late String mode = widget.model.data['memory_mode']?.toString() ?? 'off';
  @override
  Widget build(BuildContext context) => Column(children: [
        Text('这些设置决定情报与记忆的授权范围。情报受管执行还需部署允许并配置可用服务；部署未开启时不会真实调用。成功执行且发现去重后的新事件时生成站内提醒，结果请从通知打开任务查看。'
            '${NativeNotifications().supported ? "本地系统提醒需你主动点击，云推送尚未接入。" : "请刷新站内通知记录查看提醒，云推送尚未接入。"}'),
        SwitchListTile(
            title: const Text('开启情报哨兵'),
            value: enabled,
            onChanged: widget.model.saving
                ? null
                : (v) => setState(() => enabled = v)),
        SwitchListTile(
            title: const Text('自动提取关注方向'),
            subtitle: const Text(
                '同时开启情报哨兵和自动提取后，在新咨询中说“请关注原材料价格”即可生成候选。仅在本地提取，不自动关注或联网。关闭任一开关并保存，会清空待确认的候选。'),
            value: extract,
            onChanged: widget.model.saving
                ? null
                : (v) => setState(() => extract = v)),
        DropdownButtonFormField<String>(
            initialValue: mode,
            decoration: const InputDecoration(labelText: '长期记忆记录方式'),
            items: const [
              DropdownMenuItem(value: 'off', child: Text('关闭自动记录')),
              DropdownMenuItem(value: 'review', child: Text('候选需我确认')),
              DropdownMenuItem(value: 'automatic', child: Text('自动记录明确事实'))
            ],
            onChanged:
                widget.model.saving ? null : (v) => setState(() => mode = v!)),
        const SizedBox(height: 16),
        FilledButton(
            onPressed: widget.model.saving
                ? null
                : () async {
                    if (mode == 'automatic' &&
                        !await confirm(context, '授权自动记录',
                            '启用后允许后续服务自动记录明确事实；敏感、冲突内容仍需遵循授权规则。确认保存？')) {
                      return;
                    }
                    try {
                      await widget.model.mutate('PUT', widget.model.path, {
                        'version': widget.model.data['version'],
                        'enabled': enabled,
                        'auto_extract': extract,
                        'memory_mode': mode
                      });
                      await widget.model.load();
                      if (context.mounted) inform(context, '设置已由服务端保存');
                    } catch (e) {
                      if (context.mounted) inform(context, '$e');
                    }
                  },
            child: const Text('保存设置')),
      ]);
}
