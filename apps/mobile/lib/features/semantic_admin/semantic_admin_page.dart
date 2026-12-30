// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'semantic_admin_model.dart';
import 'semantic_admin_repository.dart';

class SemanticAdminPage extends StatefulWidget {
  final SemanticAdminModel model;
  const SemanticAdminPage({super.key, required this.model});
  @override
  State<SemanticAdminPage> createState() => _SemanticAdminPageState();
}

class _SemanticAdminPageState extends State<SemanticAdminPage> {
  SemanticAdminModel get model => widget.model;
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
      builder: (context, _) => Scaffold(
            appBar: AppBar(title: const Text('嵌入与重排配置'), actions: [
              IconButton(
                  tooltip: '刷新语义配置',
                  onPressed:
                      model.loading || model.busy ? null : () => model.load(),
                  icon: const Icon(Icons.refresh)),
            ]),
            body: ListView(
                keyboardDismissBehavior:
                    ScrollViewKeyboardDismissBehavior.onDrag,
                padding: const EdgeInsets.all(20),
                children: [
                  const Text('全平台共用',
                      style:
                          TextStyle(fontSize: 22, fontWeight: FontWeight.w600)),
                  const SizedBox(height: 8),
                  const Text('嵌入负责把记忆转换为向量，重排负责按相关度排序。两个用途独立保存，不使用聊天模型配置。'),
                  const SizedBox(height: 12),
                  const Text(
                      '读取和保存不会调用厂商。启用配置不会开启部署的真实调用开关；用户仍须逐次授权。此处不提供自动测试或探测。'),
                  const SizedBox(height: 16),
                  Wrap(spacing: 12, children: [
                    for (final purpose in SemanticPurpose.values)
                      ChoiceChip(
                          label: Text(purpose.label),
                          selected: model.purpose == purpose,
                          onSelected: model.loading || model.busy
                              ? null
                              : (selected) {
                                  if (selected && purpose != model.purpose) {
                                    model.load(selection: purpose);
                                  }
                                }),
                  ]),
                  if (model.loading)
                    const Padding(
                        padding: EdgeInsets.all(24),
                        child: Center(child: CircularProgressIndicator())),
                  if (model.error != null)
                    Padding(
                        padding: const EdgeInsets.symmetric(vertical: 12),
                        child: Text(model.error!,
                            style: TextStyle(
                                color: Theme.of(context).colorScheme.error))),
                  if (model.notice != null)
                    Padding(
                        padding: const EdgeInsets.symmetric(vertical: 12),
                        child: Text(model.notice!)),
                  if (!model.loading && model.configuration == null)
                    const Text('配置尚未读取。仅平台运营管理员可管理，企业管理员不具备此权限。请刷新检查权限与配置。'),
                  if (model.needsRefresh && !model.loading)
                    TextButton(
                        onPressed: model.busy ? null : () => model.load(),
                        child: const Text('刷新后重新编辑')),
                  if (model.configuration != null)
                    _SemanticEditor(
                        key: ValueKey('semantic-${model.generation}'),
                        model: model,
                        configuration: model.configuration!),
                ]),
          ));
}

class _SemanticEditor extends StatefulWidget {
  final SemanticAdminModel model;
  final SemanticConfiguration configuration;
  const _SemanticEditor(
      {super.key, required this.model, required this.configuration});
  @override
  State<_SemanticEditor> createState() => _SemanticEditorState();
}

class _SemanticEditorState extends State<_SemanticEditor> {
  late final TextEditingController address,
      identifier,
      index,
      dimensions,
      timeout;
  final secret = TextEditingController();
  late bool enabled;
  bool clearKey = false, confirming = false;
  late String unit;
  String? validation;
  SemanticConfiguration get configuration => widget.configuration;
  SemanticAdminModel get model => widget.model;
  @override
  void initState() {
    super.initState();
    address = TextEditingController(text: configuration.baseUrl);
    identifier = TextEditingController(text: configuration.modelId);
    index = TextEditingController(text: configuration.indexVersion);
    dimensions = TextEditingController(
        text:
            configuration.dimensions == 0 ? '' : '${configuration.dimensions}');
    timeout = TextEditingController(text: '${configuration.timeout}');
    enabled = configuration.enabled;
    unit = configuration.usageUnit;
  }

  @override
  void dispose() {
    secret.clear();
    for (final c in [address, identifier, index, dimensions, timeout, secret]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> save() async {
    final ticket = model.ticket;
    if (ticket == null || confirming) return;
    final draft = SemanticDraft(
        baseUrl: address.text.trim(),
        modelId: identifier.text.trim(),
        indexVersion: index.text.trim(),
        dimensions: dimensions.text.trim(),
        timeout: timeout.text.trim(),
        usageUnit: unit,
        enabled: enabled,
        clearKey: clearKey);
    final invalid = draft.validate(configuration, key: secret.text);
    if (invalid != null) {
      setState(() => validation = invalid);
      return;
    }
    setState(() {
      confirming = true;
      validation = null;
    });
    final confirmed = await showDialog<bool>(
            context: context,
            builder: (c) => AlertDialog(
                  title: const Text('确认保存语义配置'),
                  content: SingleChildScrollView(
                      child: Text(
                          '用途：${configuration.purpose.label}\n所见版本：${configuration.version}\n'
                          '将${draft.enabled ? '启用' : '停用'}此用途配置，影响全平台后续已授权的语义任务。'
                          '${draft.clearKey ? '\n将清除该用途已有密钥。' : '\n密钥留空保留，不会回显。'}'
                          '${configuration.purpose.isEmbedding ? '\n更改模型、维度或索引版本会切换索引空间；旧缓存不会自动联网重建。' : ''}'
                          '\n保存不会调用厂商，也不会开启部署的真实调用开关。')),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(c, false),
                        child: const Text('取消')),
                    FilledButton(
                        onPressed: () => Navigator.pop(c, true),
                        child: const Text('确认保存'))
                  ],
                )) ??
        false;
    if (!mounted) return;
    if (!confirmed) {
      secret.clear();
      setState(() => confirming = false);
      return;
    }
    // 确认后先移除屏幕中的秘密，提交使用短生命周期参数；失败也不恢复旧 Key。
    final key = secret.text;
    secret.clear();
    await model.save(ticket, draft, key);
    if (!mounted) return;
    setState(() => confirming = false);
  }

  Widget input(String label, TextEditingController controller,
          {int? max, bool number = false}) =>
      Padding(
          padding: const EdgeInsets.only(bottom: 16),
          child: TextField(
              controller: controller,
              enabled: model.canWrite && !confirming,
              maxLength: max,
              keyboardType: number ? TextInputType.number : TextInputType.text,
              decoration: InputDecoration(labelText: label)));

  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        const SizedBox(height: 16),
        Text(configuration.version == 0
            ? '尚未配置，可创建停用配置'
            : '配置版本 ${configuration.version} · ${configuration.enabled ? '已启用' : '已停用'}'),
        Text('协议：${configuration.purpose.protocol}'),
        Text(configuration.storageReady
            ? '服务端密钥存储已就绪'
            : '服务端密钥存储未就绪；可保存无密钥的停用配置'),
        Text(configuration.hasKey ? '已配置密钥；留空保留，原密钥不回显' : '尚未配置密钥'),
        const SizedBox(height: 16),
        input('可信 HTTPS 接入地址（Base URL）', address, max: 500),
        const Text('域名须由部署管理员加入允许名单；请按服务商协议填写路径，不在手机端修改部署配置。'),
        const SizedBox(height: 12),
        input('模型标识', identifier, max: 128),
        if (configuration.purpose.isEmbedding) ...[
          input('索引版本', index, max: 128),
          input('向量维度（1–8192）', dimensions, number: true),
          const Text('计量单位：token（固定）'),
        ] else
          DropdownButtonFormField<String>(
              initialValue: unit,
              decoration: const InputDecoration(labelText: '重排计量单位'),
              items: const [
                DropdownMenuItem(value: 'token', child: Text('token · 令牌数')),
                DropdownMenuItem(
                    value: 'request', child: Text('request · 请求次数'))
              ],
              onChanged: model.canWrite && !confirming
                  ? (v) => setState(() => unit = v!)
                  : null),
        const SizedBox(height: 16),
        input('超时秒数（5–60）', timeout, number: true),
        TextField(
            controller: secret,
            obscureText: true,
            autocorrect: false,
            enableSuggestions: false,
            enableIMEPersonalizedLearning: false,
            autofillHints: const [],
            maxLength: 4096,
            enabled: model.canWrite &&
                !confirming &&
                configuration.storageReady &&
                !clearKey,
            decoration: const InputDecoration(labelText: 'API 密钥（只写，不回显）')),
        SwitchListTile(
            contentPadding: EdgeInsets.zero,
            title: const Text('显式清除已有密钥'),
            value: clearKey,
            onChanged: model.canWrite && !confirming && configuration.hasKey
                ? (v) => setState(() {
                      clearKey = v;
                      if (v) {
                        secret.clear();
                        enabled = false;
                      }
                    })
                : null),
        SwitchListTile(
            contentPadding: EdgeInsets.zero,
            title: const Text('启用此用途配置'),
            value: enabled,
            onChanged: model.canWrite && !confirming && !clearKey
                ? (v) => setState(() => enabled = v)
                : null),
        if (validation != null)
          Text(validation!,
              style: TextStyle(color: Theme.of(context).colorScheme.error)),
        const SizedBox(height: 12),
        FilledButton(
            onPressed: model.canWrite && !confirming ? save : null,
            child: Text(model.busy ? '正在保存…' : '保存语义配置')),
      ]);
}
