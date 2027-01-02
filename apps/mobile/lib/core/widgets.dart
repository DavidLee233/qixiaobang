// SDK 3.50 的迁移提示不影响标准 Material 兼容入口；保持官方 Flutter API。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'resource.dart';

Future<void> inform(BuildContext context, String message) async {
  if (!context.mounted) return;
  ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
}

Future<bool> confirm(
  BuildContext context,
  String title,
  String message,
) async =>
    await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text(title),
        content: Text(message),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, true),
            child: const Text('确认'),
          ),
        ],
      ),
    ) ??
    false;

class FieldsPage extends StatefulWidget {
  final String title;
  final Map<String, String> fields;
  final Json initial;
  final Future<void> Function(Json) submit;
  final String? notice;
  const FieldsPage({
    super.key,
    required this.title,
    required this.fields,
    required this.submit,
    this.initial = const {},
    this.notice,
  });
  @override
  State<FieldsPage> createState() => _FieldsState();
}

class _FieldsState extends State<FieldsPage> {
  final form = GlobalKey<FormState>();
  late final Map<String, TextEditingController> controls = {
    for (final key in widget.fields.keys)
      key: TextEditingController(text: widget.initial[key]?.toString() ?? ''),
  };
  bool busy = false;
  Object? error;
  @override
  void dispose() {
    for (final c in controls.values) {
      c.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(widget.title)),
        body: Form(
          key: form,
          child: ListView(
            padding: const EdgeInsets.all(20),
            children: [
              if (widget.notice != null)
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(16),
                    child: Text(widget.notice!),
                  ),
                ),
              for (final entry in widget.fields.entries)
                Padding(
                  padding: const EdgeInsets.only(bottom: 16),
                  child: ['gender', 'category'].contains(entry.key)
                      ? DropdownButtonFormField<String>(
                          initialValue: controls[entry.key]!.text.isEmpty
                              ? null
                              : controls[entry.key]!.text,
                          decoration: InputDecoration(labelText: entry.value),
                          items: [
                            for (final item in (entry.key == 'gender'
                                    ? const {
                                        'male': '男',
                                        'female': '女',
                                        'unknown': '未知'
                                      }
                                    : const {
                                        'user_profile': '用户画像',
                                        'user_preference': '用户偏好',
                                        'business': '业务信息',
                                        'strategy': '战略规划',
                                        'knowledge': '经验知识'
                                      })
                                .entries)
                              DropdownMenuItem(
                                  value: item.key, child: Text(item.value))
                          ],
                          onChanged: (value) =>
                              controls[entry.key]!.text = value ?? '',
                          validator: (v) =>
                              v == null ? '请选择${entry.value}' : null,
                        )
                      : TextFormField(
                          controller: controls[entry.key],
                          decoration: InputDecoration(labelText: entry.value),
                          obscureText: entry.key.contains('password'),
                          minLines: 1,
                          maxLines: entry.key.contains('password') ? 1 : 4,
                          validator: (v) => entry.key == 'avatar_file_id'
                              ? null
                              : v == null || v.trim().isEmpty
                                  ? '请填写${entry.value}'
                                  : null,
                        ),
                ),
              if (error != null)
                Text(
                  '$error',
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
              FilledButton(
                onPressed: busy
                    ? null
                    : () async {
                        if (!form.currentState!.validate()) return;
                        setState(() {
                          busy = true;
                          error = null;
                        });
                        try {
                          await widget.submit({
                            for (final e in controls.entries)
                              e.key: e.key.contains('password')
                                  ? e.value.text
                                  : e.value.text.trim(),
                          });
                          if (context.mounted) Navigator.pop(context, true);
                        } catch (e) {
                          if (mounted) setState(() => error = e);
                        } finally {
                          if (mounted) setState(() => busy = false);
                        }
                      },
                child: Text(busy ? '提交中…' : '保存'),
              ),
            ],
          ),
        ),
      );
}

class DataPage extends StatefulWidget {
  final String title;
  final ResourceModel model;
  final Widget Function(BuildContext, ResourceModel) content;
  final List<Widget>? actions;
  const DataPage({
    super.key,
    required this.title,
    required this.model,
    required this.content,
    this.actions,
  });
  @override
  State<DataPage> createState() => _DataState();
}

/// 仅为主工作区的可见列表触发服务端重读；未保存表单和后台标签不参与。
class VisibleWorkspace extends InheritedWidget {
  final bool active;
  const VisibleWorkspace(
      {super.key, required this.active, required super.child});
  @override
  bool updateShouldNotify(VisibleWorkspace oldWidget) =>
      active != oldWidget.active;
}

mixin WorkspaceSync<T extends StatefulWidget> on State<T>
    implements WidgetsBindingObserver {
  ResourceModel get model;
  bool? _active;
  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final previous = _active;
    _active =
        context.dependOnInheritedWidgetOfExactType<VisibleWorkspace>()?.active;
    if (previous == false && _active == true) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        _reloadVisible();
      });
    }
  }

  void _reloadVisible() {
    if (!mounted ||
        _active != true ||
        model.recentlyRead ||
        model.loading ||
        model.saving ||
        ModalRoute.of(context)?.isCurrent != true) {
      return;
    }
    model.load();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed) return;
    if (!model.recheckOnResume) {
      _reloadVisible();
    } else if (mounted && !model.saving && ModalRoute.of(context)?.isCurrent == true) {
      // 返回前台时可能已经撤权，不沿用五秒缓存或后台尚未完成的旧请求。
      model.load();
    }
  }

  @override
  void initState() {
    super.initState();
    model.readClock = WidgetsBinding.instance.samplingClock.now;
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }
}

class _DataState extends State<DataPage>
    with WidgetsBindingObserver, WorkspaceSync<DataPage> {
  @override
  late final ResourceModel model = widget.model;
  @override
  void initState() {
    super.initState();
    model.load();
  }

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: model,
        builder: (c, _) {
          final m = model;
          return Scaffold(
            appBar: AppBar(
              title: Text(widget.title),
              actions: [
                ...?widget.actions,
                IconButton(
                  tooltip: '刷新',
                  onPressed: m.loading ? null : () => m.load(),
                  icon: const Icon(Icons.refresh),
                ),
              ],
            ),
            body: RefreshIndicator(
              onRefresh: () => m.load(),
              child: ListView(
                padding: const EdgeInsets.all(20),
                children: [
                  if (m.loading) const LinearProgressIndicator(),
                  if (m.error != null)
                    Card(
                      child: Padding(
                        padding: const EdgeInsets.all(16),
                        child: Column(
                          children: [
                            Text('${m.error}'),
                            TextButton(
                              onPressed: () => m.load(),
                              child: const Text('重试'),
                            ),
                          ],
                        ),
                      ),
                    ),
                  if (m.data != null) widget.content(c, m),
                  if (m.paginated && m.data != null) PageControls(model: m),
                  if (!m.loading && m.error == null && m.data == null)
                    const Text('暂无数据'),
                ],
              ),
            ),
          );
        },
      );
}

/// 只显示服务端提供的业务字段。隐藏任何身份令牌/内部所有权字段。
class Details extends StatelessWidget {
  final dynamic value;
  const Details(this.value, {super.key});
  @override
  Widget build(BuildContext context) {
    if (value is Map) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final e in (value as Map).entries)
            if (![
              'access_token',
              'refresh_token',
              'tenant_id',
              'owner_id',
              'user_id',
            ].contains(e.key))
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 6),
                child: e.value is Map || e.value is List
                    ? Card(
                        child: Padding(
                          padding: const EdgeInsets.all(12),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(labels[e.key] ?? '${e.key}'),
                              Details(e.value),
                            ],
                          ),
                        ),
                      )
                    : SelectableText(
                        '${labels[e.key] ?? e.key}：${e.value ?? '未填写'}',
                      ),
              ),
        ],
      );
    }
    if (value is List) {
      return Column(children: [for (final v in value as List) Details(v)]);
    }
    return SelectableText('$value');
  }
}

const labels = <String, String>{
  'paid_total_minor': '已付总额（分）',
  'refunded_total_minor': '已退款总额（分）',
  'net_total_minor': '净消费（分）',
  'order_count': '订单数',
  'available_points': '剩余帮豆',
  'consumed_points': '已消耗帮豆',
  'reserved_points': '预留帮豆',
  'completeness': '企业资料完成度（%）',
  'nickname': '昵称',
  'gender': '性别',
  'title': '标题',
  'status': '状态',
  'content': '内容',
  'name': '名称',
  'balance': '剩余帮豆',
  'used': '已使用',
  'total': '总数',
  'used_bytes': '已用字节',
  'capacity_bytes': '总容量（字节）',
  'reserved_bytes': '预留容量（字节）',
  'added_bytes': '新增容量（字节）',
  'spent_points': '已扣帮豆',
  'limit_bytes': '容量字节',
  'file_count': '文件数',
  'code': '推荐码',
  'created_at': '创建时间',
  'updated_at': '更新时间',
  'version': '版本',
  'source': '来源',
  'expires_at': '有效期',
  'points_per_cycle': '每期帮豆',
  'months': '总期数（月）',
  'next_cycle': '已处理期数',
  'starts_at': '开始时间',
  'subscription_id': '订阅编号',
  'sandbox': '测试权益',
  'active': '已激活',
  'amount_minor': '金额（最小货币单位）',
  'currency': '币种',
  'full_name': '企业全称',
  'short_name': '企业简称',
  'industry': '行业',
  'position': '岗位',
  'items': '记录',
  'request_id': '请求编号',
  'job_id': '任务编号',
  'reason': '原因',
  'enabled': '已开启',
};

/// workspace使用页码/total，commerce使用offset/limit；后者末页满页时
/// 允许再请求一页确认结束，不猜测总数。翻页保留筛选，改筛选重置第一页。
class PageControls extends StatelessWidget {
  final ResourceModel model;
  const PageControls({super.key, required this.model});
  @override
  Widget build(BuildContext context) =>
      Row(mainAxisAlignment: MainAxisAlignment.center, children: [
        TextButton(
            onPressed: model.loading || !model.hasPrevious
                ? null
                : () => model.movePage(-1),
            child: const Text('上一页')),
        Text('第 ${model.currentPage} 页'),
        TextButton(
            onPressed: !model.hasNext ? null : () => model.movePage(1),
            child: const Text('下一页')),
      ]);
}
