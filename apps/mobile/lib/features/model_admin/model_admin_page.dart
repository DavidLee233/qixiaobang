// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/api.dart';
import 'model_admin_model.dart';
import 'task_routing_page.dart';
import 'usage_review_model.dart';
import 'usage_review_page.dart';
import '../evidence_admin/evidence_admin_model.dart';
import '../evidence_admin/evidence_admin_page.dart';
import '../evidence_admin/evidence_admin_repository.dart';
import '../semantic_admin/semantic_admin_model.dart';
import '../semantic_admin/semantic_admin_page.dart';
import '../semantic_admin/semantic_admin_repository.dart';

/// 入口权限只来自平台接口；身份切换立即撤掉入口并使旧请求失效。
/// 企业identity.role即使为admin也不能推断平台权限。后端仍逐请求鉴权。
class ModelAdminEntry extends StatefulWidget {
  final Session session;
  const ModelAdminEntry({super.key, required this.session});
  @override
  State<ModelAdminEntry> createState() => _ModelAdminEntryState();
}

class _ModelAdminEntryState extends State<ModelAdminEntry> {
  bool allowed = false;
  int generation = 0;
  @override
  void initState() {
    super.initState();
    widget.session.addListener(check);
    check();
  }

  Future<void> check() async {
    final request = ++generation;
    if (mounted) setState(() => allowed = false);
    if (widget.session.identity == null) return;
    try {
      final access = await ModelAdminRepository(widget.session.api).access();
      if (mounted && request == generation && widget.session.identity != null) {
        setState(() => allowed = access);
      }
    } catch (_) {/* 权限未知时保持隐藏，不用企业角色兜底。 */}
  }

  @override
  void dispose() {
    generation++;
    widget.session.removeListener(check);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => !allowed
      ? const SizedBox.shrink()
      : ListTile(
          title: const Text('模型接入管理'),
          subtitle: const Text('平台运营管理员 · 全平台共用'),
          trailing: const Icon(Icons.chevron_right),
          onTap: () async {
            await Navigator.push(
                context,
                MaterialPageRoute<void>(
                    builder: (_) => ModelAdminPage(
                        session: widget.session,
                        model: ModelAdminModel(
                            ModelAdminRepository(widget.session.api)))));
            if (mounted) check();
          });
}

class ModelAdminPage extends StatefulWidget {
  final ModelAdminModel model;
  final Session? session;
  const ModelAdminPage({super.key, required this.model, this.session});
  @override
  State<ModelAdminPage> createState() => _ModelAdminPageState();
}

class _ModelAdminPageState extends State<ModelAdminPage> {
  ModelAdminModel get model => widget.model;
  int routingRevision = 0;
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

  Future<void> edit([Json? profile]) async {
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) =>
                ModelProfileEditor(model: model, profile: profile)));
  }

  Future<bool> confirm(String title, String content, String action) async =>
      await showDialog<bool>(
          context: context,
          builder: (c) => AlertDialog(
                  title: Text(title),
                  content: SingleChildScrollView(child: Text(content)),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(c, false),
                        child: const Text('取消')),
                    FilledButton(
                        onPressed: () => Navigator.pop(c, true),
                        child: Text(action))
                  ])) ??
      false;
  Future<void> diagnose(Json profile, String mode) async {
    final cap = {'availability': 32, 'latency': 128, 'throughput': 256}[mode];
    if (!await confirm(
        '确认第三方外发与可能收费',
        '将向“${profile['name']}”所配置的第三方厂商发送一次固定合成测试内容，不发送企业资料或聊天。'
            '本次最多输出 $cap tokens（所有测试最多256），可能产生API费用。不会自动重试。'
            '${model.liveTestsEnabled ? '' : '\n当前部署未启用真实诊断，只会记录为“已阻止”。'}',
        '确认并提交')) {
      return;
    }
    if (!mounted) return;
    await model.diagnose(model.newIntent(profile, mode));
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (c, _) => Scaffold(
          appBar: AppBar(title: const Text('模型接入管理'), actions: [
            IconButton(
                tooltip: '刷新配置与记录',
                onPressed: model.loading || model.busy ? null : model.load,
                icon: const Icon(Icons.refresh))
          ]),
          body: model.loading
              ? const Center(child: CircularProgressIndicator())
              : ListView(padding: const EdgeInsets.all(20), children: [
                  if (model.error != null)
                    Text(model.error!,
                        style: TextStyle(color: Theme.of(c).colorScheme.error)),
                  if (!model.allowed) ...[
                    const Text('仅平台运营管理员可访问；企业管理员不具备此权限。'),
                    TextButton(
                        onPressed: model.load, child: const Text('重新检查权限')),
                  ] else ...[
                    const Text('全平台共用接入配置',
                        style: TextStyle(
                            fontSize: 22, fontWeight: FontWeight.w600)),
                    const SizedBox(height: 8),
                    const Text('保存配置不会调用厂商。模型标识须按所购区域与官方授权填写。'),
                    ListTile(
                        contentPadding: EdgeInsets.zero,
                        title: const Text('用量核对与结案'),
                        subtitle: const Text('核对未知费用、释放预留并查看审计回执'),
                        trailing: const Icon(Icons.chevron_right),
                        onTap: () => Navigator.push(
                            context,
                            MaterialPageRoute<void>(
                                builder: (_) => UsageReviewPage(
                                    model: UsageReviewModel(
                                        model.repository.api))))),
                    ListTile(
                        contentPadding: EdgeInsets.zero,
                        title: const Text('会议与报告用量核对'),
                        subtitle: const Text('按任务阶段核对音频或文本用量与结案回执'),
                        trailing: const Icon(Icons.chevron_right),
                        onTap: () => Navigator.push(
                            context,
                            MaterialPageRoute<void>(
                                builder: (_) => UsageReviewPage(
                                    model: UsageReviewModel(
                                        model.repository.api,
                                        tasks: true))))),
                    Text(model.storageReady
                        ? '服务端密钥存储已就绪'
                        : '服务端密钥存储未就绪，暂不能保存新密钥'),
                    Text(model.liveTestsEnabled
                        ? '真实诊断已启用；每次仍需确认'
                        : '真实诊断未启用，提交记录将显示已阻止'),
                    const SizedBox(height: 12),
                    OutlinedButton(
                      onPressed: model.busy
                          ? null
                          : () => Navigator.push(
                              c,
                              MaterialPageRoute<void>(
                                builder: (_) => TaskRoutingPage(
                                    api: model.repository.api,
                                    profiles: model.profiles),
                              )),
                      child: const Text('按用途选择模型'),
                    ),
                    OutlinedButton(
                        onPressed: model.busy
                            ? null
                            : () => Navigator.push(
                                c,
                                MaterialPageRoute<void>(
                                    builder: (_) => SemanticAdminPage(
                                        model: SemanticAdminModel(
                                            SemanticAdminRepository(
                                                model.repository.api))))),
                        child: const Text('嵌入与重排配置')),
                    OutlinedButton(
                        onPressed: model.busy
                            ? null
                            : () {
                                final evidence = EvidenceAdminModel(
                                    EvidenceAdminRepository(
                                        model.repository.api),
                                    session: widget.session);
                                Navigator.push(
                                    c,
                                    MaterialPageRoute<void>(
                                        builder: (_) => EvidenceAdminPage(
                                            model: evidence)));
                              },
                        child: const Text('外部资料服务')),
                    const SizedBox(height: 8),
                    DropdownButtonFormField<String>(
                        key: ValueKey(
                            'routing-$routingRevision-${model.routing['version']}'),
                        initialValue: model.routing['default_profile_id'] ?? '',
                        isExpanded: true,
                        decoration: const InputDecoration(labelText: '全平台默认模型'),
                        items: [
                          const DropdownMenuItem(
                              value: '', child: Text('不设置默认模型')),
                          for (final p in model.profiles)
                            DropdownMenuItem(
                                value: p['id'] as String,
                                enabled: p['enabled'] == true &&
                                    p['has_api_key'] == true,
                                child: Text('${p['name']}',
                                    overflow: TextOverflow.ellipsis))
                        ],
                        onChanged: model.busy
                            ? null
                            : (id) async {
                                if (id == null ||
                                    id ==
                                        (model.routing['default_profile_id'] ??
                                            '')) {
                                  return;
                                }
                                if (await confirm(
                                    '更改全平台默认模型', '该设置为全平台共用，确认更改？', '确认更改')) {
                                  await model
                                      .setDefault(id.isEmpty ? null : id);
                                }
                                if (mounted) {
                                  setState(() => routingRevision++);
                                }
                              }),
                    const SizedBox(height: 12),
                    FilledButton.icon(
                        onPressed: model.busy ||
                                model.presets.isEmpty ||
                                model.profiles.length >= 100
                            ? null
                            : () => edit(),
                        icon: const Icon(Icons.add),
                        label: const Text('新增接入配置')),
                    if (model.profiles.isEmpty)
                      const Padding(
                          padding: EdgeInsets.all(16), child: Text('尚无接入配置')),
                    for (final profile in model.profiles)
                      Card(
                          child: Padding(
                              padding: const EdgeInsets.all(16),
                              child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                        '${profile['name']}${model.isDefault(profile) ? ' · 默认' : ''}',
                                        style:
                                            Theme.of(c).textTheme.titleMedium),
                                    Text(
                                        '${profile['enabled'] == true ? '已启用' : '已停用'} · ${profile['has_api_key'] == true ? '密钥已配置' : '未配置密钥'}'),
                                    SelectableText('模型：${profile['model_id']}'),
                                    SelectableText(
                                        '接入地址：${profile['base_url']}'),
                                    Text(
                                        '手工配额：${profile['configured_tpm'] ?? '未填写'} tokens/分钟；${profile['configured_rpm'] ?? '未填写'} 请求/分钟'),
                                    const Text(
                                        '手工配额不是实测上限。默认配置需先取消默认，才能停用、清除密钥或删除。'),
                                    Wrap(spacing: 8, children: [
                                      TextButton(
                                          onPressed: model.busy
                                              ? null
                                              : () => edit(profile),
                                          child: const Text('编辑')),
                                      TextButton(
                                          onPressed: model.busy ||
                                                  model.isDefault(profile)
                                              ? null
                                              : () async {
                                                  if (await confirm(
                                                      '删除接入配置',
                                                      '将删除此配置及服务端保存的密钥，确认继续？',
                                                      '确认删除')) {
                                                    await model.delete(profile);
                                                  }
                                                },
                                          child: const Text('删除')),
                                      for (final mode in const {
                                        'availability': '可用性',
                                        'latency': '首字延迟',
                                        'throughput': '样本吞吐'
                                      }.entries)
                                        TextButton(
                                            onPressed: model.busy
                                                ? null
                                                : () =>
                                                    diagnose(profile, mode.key),
                                            child: Text('测试${mode.value}')),
                                    ])
                                  ]))),
                    if (model.pendingIntent != null) ...[
                      const Text('上次提交结果未知，请先刷新记录。若重试将沿用同一意图编号，不创建新的收费意图。'),
                      TextButton(
                          onPressed: model.busy
                              ? null
                              : () async {
                                  final intent = model.pendingIntent;
                                  if (intent != null &&
                                      await confirm(
                                          '重试原诊断意图',
                                          '仍会向已确认的第三方发送合成测试，可能收费，最多256输出tokens。同一意图不会自动重复执行。',
                                          '确认重试')) {
                                    await model.diagnose(intent);
                                  }
                                },
                          child: const Text('重试原提交')),
                    ],
                    const Divider(),
                    Text('诊断记录', style: Theme.of(c).textTheme.titleLarge),
                    const Text('首字节与首个内容字分别记录。样本吞吐不是厂商配额或持续容量；缺失数据不按零估算。'),
                    const SizedBox(height: 12),
                    DropdownButtonFormField<String>(
                        key: ValueKey('history-${model.profileFilter}'),
                        initialValue: model.profileFilter ?? '',
                        isExpanded: true,
                        decoration: const InputDecoration(labelText: '按接入配置筛选'),
                        items: [
                          const DropdownMenuItem(
                              value: '', child: Text('全部配置')),
                          if (model.profileFilter != null &&
                              !model.profiles
                                  .any((p) => p['id'] == model.profileFilter))
                            DropdownMenuItem(
                                value: model.profileFilter,
                                child: const Text('历史接入配置')),
                          for (final p in model.profiles)
                            DropdownMenuItem(
                                value: p['id'] as String,
                                child: Text('${p['name']}',
                                    overflow: TextOverflow.ellipsis))
                        ],
                        onChanged: model.historyLoading
                            ? null
                            : (id) => model.loadHistory(
                                filter: id == '' ? null : id,
                                changeFilter: true)),
                    if (model.historyLoading) const LinearProgressIndicator(),
                    if (model.historyError != null) Text(model.historyError!),
                    TextButton(
                        onPressed:
                            model.historyLoading ? null : model.loadHistory,
                        child: const Text('刷新诊断记录')),
                    if (!model.historyLoading &&
                        model.historyError == null &&
                        model.diagnostics.isEmpty)
                      const Text('暂无诊断记录'),
                    for (final record in model.diagnostics)
                      DiagnosticCard(
                          record: record,
                          profileName: model.profiles
                                  .where((p) => p['id'] == record['profile_id'])
                                  .map((p) => '${p['name']}')
                                  .firstOrNull ??
                              '历史接入配置'),
                    Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                      TextButton(
                          onPressed: model.canPrevious
                              ? () => model.loadHistory(
                                  at: model.offset - ModelAdminModel.pageSize)
                              : null,
                          child: const Text('上一页')),
                      Text(
                          '第 ${model.offset ~/ ModelAdminModel.pageSize + 1} 页 · 共 ${model.total} 条'),
                      TextButton(
                          onPressed: model.canNext
                              ? () => model.loadHistory(
                                  at: model.offset + ModelAdminModel.pageSize)
                              : null,
                          child: const Text('下一页')),
                    ]),
                  ],
                ])));
}

class DiagnosticCard extends StatelessWidget {
  final Json record;
  final String profileName;
  const DiagnosticCard(
      {super.key, required this.record, required this.profileName});
  @override
  Widget build(BuildContext context) {
    final result = record['result'] is Map ? record['result'] as Map : const {};
    final state = const {
          'blocked': '已阻止',
          'queued': '等待处理',
          'running': '执行中',
          'succeeded': '已完成',
          'failed': '失败',
          'unknown': '结果未知',
          'cancelled': '已取消'
        }[record['state']] ??
        '状态待确认';
    final reason = const {
      'live_tests_disabled': '部署未启用真实诊断',
      'profile_disabled': '接入配置未启用',
      'missing_key': '尚未配置密钥',
      'vault_unavailable': '服务端密钥存储未就绪'
    }[result['error_code']];
    final limits = result['rate_limits'];
    return Card(
        child: Padding(
            padding: const EdgeInsets.all(16),
            child:
                Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('$profileName · $state',
                  style: Theme.of(context).textTheme.titleMedium),
              Text('测试：${const {
                    'availability': '可用性',
                    'latency': '首字延迟',
                    'throughput': '样本吞吐'
                  }[record['mode']] ?? '待确认'}'),
              Text('提交时间：${record['created_at'] ?? '暂无'}'),
              if (reason != null) Text(reason),
              for (final entry in const {
                'ttfb_ms': '首字节（毫秒）',
                'ttft_ms': '首个内容字（毫秒）',
                'total_ms': '总耗时（毫秒）',
                'input_tokens': '输入tokens',
                'output_tokens': '输出tokens',
                'observed_output_tpm': '本次样本输出tokens/分钟'
              }.entries)
                Text(
                    '${entry.value}：${result[entry.key] is num ? result[entry.key] : '未提供'}'),
              const Text('厂商响应头声明的限额（不是实测容量）'),
              if (limits is! Map || limits.isEmpty) const Text('未提供'),
              if (limits is Map)
                for (final e in limits.entries)
                  if (RegExp(r'^(x-ratelimit-|anthropic-ratelimit-)[a-z-]+$|^retry-after$')
                          .hasMatch('${e.key}') &&
                      RegExp(r'^[A-Za-z0-9.,: /+_-]{1,128}$')
                          .hasMatch('${e.value}'))
                    Text('${e.key}：${e.value}'),
            ])));
  }
}

class ModelProfileEditor extends StatefulWidget {
  final ModelAdminModel model;
  final Json? profile;
  const ModelProfileEditor({super.key, required this.model, this.profile});
  @override
  State<ModelProfileEditor> createState() => _ModelProfileEditorState();
}

class _ModelProfileEditorState extends State<ModelProfileEditor> {
  final form = GlobalKey<FormState>();
  final name = TextEditingController(),
      base = TextEditingController(),
      modelId = TextEditingController();
  final keyInput = TextEditingController(),
      tpm = TextEditingController(),
      rpm = TextEditingController(),
      timeout = TextEditingController();
  late String vendor, protocol, cap;
  bool enabled = false, clearKey = false;
  bool get isDefault =>
      widget.profile != null && widget.model.isDefault(widget.profile!);
  Json get preset =>
      widget.model.presets.firstWhere((p) => p['vendor'] == vendor);
  List<String> get protocols => List<String>.from(preset['protocols']);
  List<String> get caps => outputLimitFields(protocol);
  String get recommendedCap => recommendedOutputLimitField(preset, protocol);
  @override
  void initState() {
    super.initState();
    final p = widget.profile;
    final preset = p == null
        ? widget.model.presets.first
        : widget.model.presets.firstWhere((v) => v['vendor'] == p['vendor']);
    vendor = preset['vendor'];
    protocol = p?['protocol'] ?? (preset['protocols'] as List).first;
    // 编辑时保留已有合法值，不能因 catalog 推荐变化而静默改写；
    // 新建或旧值已不符合协议时，才采用经过协议白名单校验的推荐。
    final existingCap = p?['output_limit_field'];
    cap = existingCap is String && caps.contains(existingCap)
        ? existingCap
        : recommendedCap;
    name.text = p?['name'] ?? '';
    base.text = p?['base_url'] ?? preset['base_url'] ?? '';
    modelId.text = p?['model_id'] ?? '';
    tpm.text = '${p?['configured_tpm'] ?? ''}';
    rpm.text = '${p?['configured_rpm'] ?? ''}';
    timeout.text = '${p?['timeout_seconds'] ?? 30}';
    enabled = p?['enabled'] == true;
  }

  @override
  void dispose() {
    for (final c in [name, base, modelId, keyInput, tpm, rpm, timeout]) {
      c.clear();
      c.dispose();
    }
    super.dispose();
  }

  String? positive(String? value, int max,
      {bool optional = true, int min = 1}) {
    if (optional && (value == null || value.isEmpty)) return null;
    final parsed = int.tryParse(value ?? '');
    return parsed == null || parsed < min || parsed > max
        ? '请输入$min至$max的整数'
        : null;
  }

  Future<void> submit() async {
    if (!form.currentState!.validate() || widget.model.busy) return;
    final values = <String, dynamic>{
      'name': name.text.trim(),
      'vendor': vendor,
      'protocol': protocol,
      'base_url': base.text.trim(),
      'model_id': modelId.text.trim(),
      'enabled': enabled,
      'output_limit_field': cap,
      'configured_tpm': int.tryParse(tpm.text),
      'configured_rpm': int.tryParse(rpm.text),
      'timeout_seconds': int.parse(timeout.text),
      'clear_key': clearKey,
      if (keyInput.text.isNotEmpty) 'api_key': keyInput.text
    };
    keyInput.clear();
    final saved = await widget.model.save(values, profile: widget.profile);
    if (mounted && saved) Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: widget.model,
      builder: (c, _) => Scaffold(
          appBar:
              AppBar(title: Text(widget.profile == null ? '新增模型接入' : '编辑模型接入')),
          body: Form(
              key: form,
              child: ListView(padding: const EdgeInsets.all(20), children: [
                const Text('平台共用配置。保存不会调用厂商；密钥只发送到本服务端加密存储，不写入本地草稿。'),
                const SizedBox(height: 16),
                TextFormField(
                    controller: name,
                    maxLength: 80,
                    decoration: const InputDecoration(labelText: '配置名称'),
                    validator: (v) =>
                        v == null || v.trim().isEmpty ? '请输入名称' : null),
                DropdownButtonFormField<String>(
                    initialValue: vendor,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: '厂商预设'),
                    items: [
                      for (final p in widget.model.presets)
                        DropdownMenuItem(
                            value: p['vendor'] as String,
                            child: Text('${p['label']}'))
                    ],
                    onChanged: widget.model.busy
                        ? null
                        : (v) {
                            if (v == null || v == vendor) return;
                            setState(() {
                              vendor = v;
                              protocol = protocols.first;
                              cap = recommendedCap;
                              base.text = widget.model.presets.firstWhere(
                                      (p) => p['vendor'] == v)['base_url'] ??
                                  '';
                            });
                          }),
                if (widget.model.presets
                        .firstWhere((p) => p['vendor'] == vendor)['notice']
                    case final String notice)
                  Text(notice),
                const SizedBox(height: 16),
                DropdownButtonFormField<String>(
                    key: ValueKey('protocol-$vendor'),
                    initialValue: protocol,
                    decoration: const InputDecoration(labelText: '接入协议'),
                    items: [
                      for (final p in protocols)
                        DropdownMenuItem(
                            value: p,
                            child: Text(const {
                                  'openai_chat': 'OpenAI Chat兼容',
                                  'openai_responses': 'OpenAI Responses',
                                  'anthropic_messages': 'Anthropic Messages'
                                }[p] ??
                                p))
                    ],
                    onChanged: widget.model.busy
                        ? null
                        : (v) {
                            if (v != null && v != protocol) {
                              setState(() {
                                protocol = v;
                                cap = recommendedCap;
                              });
                            }
                          }),
                const SizedBox(height: 16),
                TextFormField(
                    controller: base,
                    maxLength: 500,
                    decoration: const InputDecoration(
                        labelText: '可信HTTPS接入地址（Base URL）'),
                    validator: (v) {
                      final uri = Uri.tryParse(v?.trim() ?? '');
                      return uri == null ||
                              uri.scheme != 'https' ||
                              uri.host.isEmpty ||
                              uri.userInfo.isNotEmpty ||
                              uri.hasQuery ||
                              uri.hasFragment
                          ? '请输入无凭据和查询参数的HTTPS地址'
                          : null;
                    }),
                TextFormField(
                    controller: modelId,
                    maxLength: 160,
                    decoration: const InputDecoration(
                        labelText: '模型标识', hintText: '按官方授权填写，不预设最新型号'),
                    validator: (v) => !RegExp(r'^[A-Za-z0-9][A-Za-z0-9._:/-]*$')
                            .hasMatch(v?.trim() ?? '')
                        ? '请填写有效的官方模型标识'
                        : null),
                Text(widget.profile?['has_api_key'] == true
                    ? '密钥已配置。厂商、协议和地址不变时，留空保留原密钥。'
                    : '尚未配置密钥；可先保存停用配置'),
                TextFormField(
                    controller: keyInput,
                    obscureText: true,
                    enableSuggestions: false,
                    autocorrect: false,
                    enableIMEPersonalizedLearning: false,
                    maxLength: 4096,
                    enabled: widget.model.storageReady &&
                        !clearKey &&
                        !widget.model.busy,
                    decoration: const InputDecoration(labelText: 'API密钥（不回显）'),
                    validator: (v) => v != null &&
                            v.isNotEmpty &&
                            !RegExp(r'^[\x21-\x7e]+$').hasMatch(v)
                        ? '密钥不能包含空白或非ASCII字符'
                        : null),
                SwitchListTile(
                    title: const Text('显式清除已有密钥'),
                    value: clearKey,
                    onChanged: isDefault || widget.model.busy
                        ? null
                        : (v) => setState(() {
                              clearKey = v;
                              if (v) keyInput.clear();
                            })),
                SwitchListTile(
                    title: const Text('启用此配置'),
                    value: enabled,
                    onChanged: isDefault || widget.model.busy
                        ? null
                        : (v) => setState(() => enabled = v)),
                if (isDefault) const Text('当前为默认配置；请先返回取消或更换默认模型，才能停用或清除密钥。'),
                DropdownButtonFormField<String>(
                    key: ValueKey('cap-$vendor-$protocol'),
                    initialValue: cap,
                    decoration: const InputDecoration(labelText: '输出长度参数'),
                    items: [
                      for (final field in caps)
                        DropdownMenuItem(value: field, child: Text(field))
                    ],
                    onChanged: widget.model.busy
                        ? null
                        : (v) => setState(() => cap = v ?? cap)),
                const SizedBox(height: 16),
                TextFormField(
                    controller: tpm,
                    keyboardType: TextInputType.number,
                    decoration:
                        const InputDecoration(labelText: '手工配额tokens/分钟（可留空）'),
                    validator: (v) => positive(v, 2147483647)),
                const SizedBox(height: 16),
                TextFormField(
                    controller: rpm,
                    keyboardType: TextInputType.number,
                    decoration:
                        const InputDecoration(labelText: '手工配额请求/分钟（可留空）'),
                    validator: (v) => positive(v, 1000000)),
                const Text('以上是人工填写的账户配额，不是诊断得到的实测容量。'),
                const SizedBox(height: 16),
                TextFormField(
                    controller: timeout,
                    keyboardType: TextInputType.number,
                    decoration: const InputDecoration(labelText: '超时秒数（5–60）'),
                    validator: (v) => positive(v, 60, optional: false, min: 5)),
                if (widget.model.error != null)
                  Text(widget.model.error!,
                      style: TextStyle(color: Theme.of(c).colorScheme.error)),
                const SizedBox(height: 16),
                FilledButton(
                    onPressed: widget.model.busy ? null : submit,
                    child: Text(widget.model.busy ? '保存中…' : '保存配置')),
              ]))));
}
