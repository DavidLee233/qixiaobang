// 保持与当前项目锁定的 Flutter SDK 及现有页面一致。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'evidence_admin_model.dart';
import 'evidence_admin_repository.dart';
import 'evidence_configuration.dart';

class EvidenceAdminPage extends StatefulWidget {
  final EvidenceAdminModel model;
  const EvidenceAdminPage({super.key, required this.model});

  @override
  State<EvidenceAdminPage> createState() => _EvidenceAdminPageState();
}

class _EvidenceAdminPageState extends State<EvidenceAdminPage> {
  EvidenceAdminModel get model => widget.model;
  final scroll = ScrollController();
  final secret = TextEditingController();
  final timeout = TextEditingController();
  final runs = TextEditingController();
  final scans = TextEditingController();
  final maxConcurrent = TextEditingController();
  final dailyCalls = TextEditingController();
  final unitCost = TextEditingController();
  final dailyBudget = TextEditingController();
  EvidenceConfiguration? seen;
  EvidenceProvider? provider;
  Credential credential = Credential.deployment;
  final hosts = <String>{};
  bool clearKey = false, confirming = false;
  String? validation;

  bool get locked => model.busy || confirming || !model.active;
  // 点击可能早于会话变更通知。先撤销失效身份，再处理界面的忙碌状态。
  bool canAct() => model.checkSession() && !locked;

  EvidenceLimitInput get limitInput => (
        maxConcurrent: maxConcurrent.text,
        dailyCalls: dailyCalls.text,
        unitCostFen: unitCost.text,
        dailyBudgetFen: dailyBudget.text,
      );

  bool get dirty {
    if (seen == null) return false;
    final initial = seen!.initial;
    return secret.text.isNotEmpty ||
        clearKey ||
        provider != initial.provider ||
        credential != initial.credential ||
        timeout.text != '${initial.timeout}' ||
        runs.text != '${initial.runs}' ||
        scans.text != '${initial.scans}' ||
        (seen!.usage != null && limitInput != initial.limits.input) ||
        hosts.length != initial.hosts.length ||
        !hosts.containsAll(initial.hosts);
  }

  @override
  void initState() {
    super.initState();
    model.addListener(sync);
    model.load();
  }

  void sync() {
    final next = model.configuration;
    if (!identical(seen, next)) {
      seen = next;
      secret.clear();
      validation = null;
      clearKey = false;
      final initial = next?.initial;
      provider = initial?.provider;
      credential = initial?.credential ?? Credential.deployment;
      timeout.text = initial == null ? '' : '${initial.timeout}';
      runs.text = initial == null ? '' : '${initial.runs}';
      scans.text = initial == null ? '' : '${initial.scans}';
      final limits = initial?.limits.input;
      maxConcurrent.text = limits?.maxConcurrent ?? '';
      dailyCalls.text = limits?.dailyCalls ?? '';
      unitCost.text = limits?.unitCostFen ?? '';
      dailyBudget.text = limits?.dailyBudgetFen ?? '';
      hosts.clear();
      if (next != null) {
        hosts.addAll(next.initial.hosts.where(next.allowedHosts.contains));
      }
    }
    if (!model.busy && scroll.hasClients) scroll.jumpTo(0);
    setState(() {});
  }

  @override
  void dispose() {
    model.removeListener(sync);
    model.dispose();
    secret.clear();
    for (final field in [
      secret,
      timeout,
      runs,
      scans,
      maxConcurrent,
      dailyCalls,
      unitCost,
      dailyBudget
    ]) {
      field.dispose();
    }
    scroll.dispose();
    super.dispose();
  }

  Future<bool> confirm(String title, String message, String action) async {
    if (!canAct()) return false;
    FocusScope.of(context).unfocus();
    setState(() => confirming = true);
    final ok = await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text(title),
        content: SingleChildScrollView(child: Text(message)),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(c, false),
              child: const Text('取消')),
          FilledButton(
              onPressed: () => Navigator.pop(c, true), child: Text(action)),
        ],
      ),
    );
    if (!mounted) return false;
    setState(() => confirming = false);
    return model.checkSession() && ok == true;
  }

  Future<void> reload([EvidenceKind? kind]) async {
    if (!canAct()) return;
    if (dirty &&
        !await confirm('放弃未保存的修改？', '重新读取会清空本页输入，包括尚未保存的密钥。', '放弃修改')) {
      return;
    }
    if (mounted) await model.load(kind);
  }

  Future<void> change(
      EvidenceConfiguration current, EvidenceAction action) async {
    if (!canAct()) return;
    final publish = action == EvidenceAction.publish;
    if (publish &&
        (dirty || current.draft == null || current.draftTargetError != null)) {
      return;
    }
    final message = [
      '${_serviceLabel(current)} · 版本 ${current.version}',
      if (current.kind.supportsProviders) ...[
        if (current.published case final active?)
          '已发布：${_target(current, active.provider)}'
        else if (current.state == EvidenceState.deployment)
          '部署默认：${_target(current, null)}',
        if (current.draft case final saved?)
          '${publish ? '将发布' : '保留草稿'}：${_target(current, saved.provider)}',
      ],
      if (publish) ...[
        '将用已保存的草稿替换当前设置，影响全平台后续调用。部署开关、租户许可和部署上限仍然有效。',
        // 只用保存回执中的域名、凭据来源和限额，防止用当前编辑值描述旧版本。
        if (current.kind.isOcr) ...[
          _summary(current, current.draft!),
          _ocrDisclosure,
        ] else if (current.usage != null)
          _limitSummary(current.draft!.limits),
        if (current.usage != null) '发布不会重置当日用量。',
      ] else ...[
        '阻止后续调用，清空发布版，保留已保存的草稿。停用不会恢复部署配置，需要重新发布才能启用。',
        if (dirty) '本页未保存的修改将丢失。',
      ],
    ].join('\n');
    final ok = await confirm(
        publish ? '发布已保存的草稿？' : '停用全平台服务？', message, publish ? '确认发布' : '确认停用');
    if (mounted) await model.change(current, action, confirmed: ok);
  }

  Future<void> save(EvidenceConfiguration current) async {
    if (!canAct()) return;
    final draft = EvidenceDraft(
        credential: credential,
        provider: provider,
        switchToBuiltin: current.initial.provider != null && provider == null,
        timeout: timeout.text,
        runs: runs.text,
        scans: scans.text,
        limits: current.usage == null ? null : limitInput,
        hosts: hosts,
        clearKey: clearKey);
    final invalid = draft.validate(current, secret.text);
    setState(() => validation = invalid);
    if (invalid != null) {
      FocusScope.of(context).unfocus();
      return;
    }
    if (clearKey) {
      final ok = await confirm(
          '清除草稿密钥？',
          [
            '${_serviceLabel(current)} · 版本 ${current.version}',
            if (current.kind.supportsProviders) ...[
              '原草稿：${_target(current, current.initial.provider)}',
              if (provider != current.initial.provider)
                '将保存：${_target(current, provider)}',
            ],
            '保存后删除草稿中的加密密钥。当前生效设置不变。',
          ].join('\n'),
          '确认清除并保存');
      if (!mounted || !ok) return;
    }
    // 请求发出前先移除编辑框内的明文，失败或冲突后不回填、不重放。
    final key = secret.text;
    secret.clear();
    await model.save(current, draft, key);
  }

  void edit([VoidCallback? update]) {
    if (!canAct()) return;
    setState(() {
      update?.call();
      validation = null;
    });
  }

  @override
  Widget build(BuildContext context) {
    final current = model.configuration;
    final theme = Theme.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('外部资料服务'), actions: [
        IconButton(
            tooltip: '刷新外部资料配置',
            onPressed: locked ? null : () => reload(),
            icon: const Icon(Icons.refresh)),
      ]),
      body: SafeArea(
          child: SingleChildScrollView(
        controller: scroll,
        keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
        padding: const EdgeInsets.all(18),
        child:
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Wrap(spacing: 8, runSpacing: 4, children: [
            for (final kind in EvidenceKind.values)
              ChoiceChip(
                  label: Text(current?.kind == kind
                      ? _serviceLabel(current!)
                      : kind.label),
                  selected: kind == model.kind,
                  onSelected: locked
                      ? null
                      : (selected) {
                          if (selected && kind != model.kind) reload(kind);
                        }),
          ]),
          const SizedBox(height: 12),
          if (model.busy) const LinearProgressIndicator(),
          if (model.error != null)
            Text(model.error!,
                style: TextStyle(color: theme.colorScheme.error)),
          if (current == null && !model.busy) ...[
            const Text('仅平台运营管理员可访问，企业管理员没有此权限。'),
            if (model.active)
              OutlinedButton(
                  onPressed: () => reload(), child: const Text('刷新后重新编辑')),
          ],
          if (current != null) ...[
            if (model.notice != null)
              Semantics(
                  liveRegion: true,
                  child: Text(model.notice!,
                      style: TextStyle(color: theme.colorScheme.primary))),
            _Status(current),
            const SizedBox(height: 8),
            Text(current.draft == null ? '新建草稿' : '已保存的草稿',
                style: theme.textTheme.titleMedium),
            if (current.draft != null) Text(_summary(current, current.draft!)),
            if (current.draftTargetError case final message? when !dirty)
              Text(message, style: TextStyle(color: theme.colorScheme.error)),
            if (dirty) const Text('有未保存的修改，保存后才能测试或发布。'),
            Wrap(spacing: 10, children: [
              OutlinedButton(
                  onPressed: locked ||
                          dirty ||
                          current.draft == null ||
                          current.providerExpired(current.draft?.provider)
                      ? null
                      : () => model.probe(current),
                  child: const Text('离线测试')),
              FilledButton(
                  onPressed: locked ||
                          dirty ||
                          current.draft == null ||
                          current.draftTargetError != null
                      ? null
                      : () => change(current, EvidenceAction.publish),
                  child: const Text('发布草稿')),
            ]),
            const Text('仅用合成样本测试适配器，不访问外部服务，不验证密钥。'),
            const Divider(height: 32),
            Text('编辑草稿', style: theme.textTheme.titleMedium),
            if (current.kind.supportsProviders) ...providerFields(current),
            if (current.kind.usesHosts) ...hostFields(current),
            if (!current.kind.isWeb && !current.providerExpired(provider))
              ...credentialFields(current),
            number('超时秒数（1–8）', timeout),
            if (current.kind.isOcr) ...[
              number('每企业每日页请求上限（1–1000）', runs),
              const Text('每次请求只发送一页。同一企业的用户共用此上限。'),
            ] else ...[
              number('每日决策任务上限（1–1000）', runs),
              if (current.kind.hasScans) number('每日自动情报上限（1–24）', scans),
              Text('全平台共用每日决策次数。'
                  '${current.kind.hasScans ? '自动情报按每人每日计数。' : ''}'
                  '超时和每日上限取配置与部署中较低的值。'),
            ],
            if (current.usage != null) ...limitFields(current),
            const Text('保存只更新草稿，发布后才生效。'),
            if (validation != null)
              Semantics(
                  liveRegion: true,
                  child: Text(validation!,
                      style: TextStyle(color: theme.colorScheme.error))),
            const SizedBox(height: 10),
            FilledButton(
                onPressed: locked || current.providerExpired(provider)
                    ? null
                    : () => save(current),
                child: const Text('保存草稿')),
            if (current.state != EvidenceState.disabled)
              TextButton(
                  onPressed: locked
                      ? null
                      : () => change(current, EvidenceAction.disable),
                  style: TextButton.styleFrom(
                      foregroundColor: theme.colorScheme.error),
                  child: const Text('停用服务')),
          ],
        ]),
      )),
    );
  }

  List<Widget> limitFields(EvidenceConfiguration current) {
    final theme = Theme.of(context);
    final unit = switch (current.kind) {
      EvidenceKind.search => provider == null ? '每次博查搜索计 1 次。' : '每次搜索计 1 次。',
      EvidenceKind.web => '每次读取一个网页计 1 次。',
      EvidenceKind.document => '每次提交 PDF、每次轮询各计 1 次。',
      EvidenceKind.ocr => '每次发送单页 PNG 计 1 次。',
    };
    return [
      const Divider(height: 32),
      Text('平台共享限额', style: theme.textTheme.titleMedium),
      Text(switch (current.kind) {
        EvidenceKind.ocr => '各企业共用以下外部 OCR 限额，每次页请求按一份单价估算。',
        EvidenceKind.document => '全平台共用 PDF 解析限额。',
        _ => '决策和自动情报在全平台共用本服务的限额。',
      }),
      Text(current.kind.isOcr ? unit : '$unit每次按一份单价估算，已含内部传输。'),
      const Text('旧版客户端保存时沿用草稿限额。旧配置没有限额时，默认并发 4、每日 1000 次，未定价。'),
      number('最大并发数', maxConcurrent, helper: '1–32'),
      number('每日调用上限', dailyCalls, helper: '1–100000 次，按 UTC 日计'),
      Text(current.initial.limits.unitCostFen == null
          ? '单价和每日预算一起填。两项留空表示未定价，不设金额限制。'
          : '草稿已定价，单价和每日预算都必须填写。'),
      number('单价（分/次）', unitCost, helper: '0–1000000，填 0 表示免费'),
      number('每日预算（分）', dailyBudget, helper: '0–1000000000'),
      Text('单价为正且预算为 0 时，发布后将阻止调用。',
          style: (int.tryParse(unitCost.text) ?? 0) > 0 &&
                  int.tryParse(dailyBudget.text) == 0
              ? TextStyle(color: theme.colorScheme.error)
              : null),
    ];
  }

  Widget number(String label, TextEditingController controller,
          {String? helper}) =>
      Padding(
          padding: const EdgeInsets.symmetric(vertical: 10),
          child: TextField(
              key: ValueKey(label),
              controller: controller,
              enabled: !locked && seen?.providerExpired(provider) != true,
              keyboardType: TextInputType.number,
              onChanged: (_) => edit(),
              decoration: InputDecoration(
                  labelText: label, helperText: helper, helperMaxLines: 3)));

  List<Widget> providerFields(EvidenceConfiguration current) {
    // 没有扩展项的旧服务保留原表单。即使名单已清空，失效草稿也必须
    // 由运营者主动选择内置目标，不能因列表为空自动回退。
    if (current.providers.isEmpty && current.initial.provider == null) {
      return [];
    }
    final expired = current.providerExpired(provider);
    return [
      const Text('供应商'),
      if (expired)
        Text('原供应商已失效，请重新选择。旧密钥不能转给新供应商。',
            style: TextStyle(color: Theme.of(context).colorScheme.error)),
      RadioGroup<String>(
          // ID 必须以小写字母开头，空串只代表显式内置选项，null 表示尚未改选。
          groupValue: expired ? null : provider?.id ?? '',
          onChanged: (id) {
            if (id == null) return;
            final next = id.isEmpty
                ? null
                : current.providers.singleWhere((item) => item.id == id);
            if (provider == next) return;
            edit(() {
              secret.clear();
              clearKey = false;
              provider = next;
              if (next != null) credential = Credential.vault;
            });
          },
          child: Column(children: [
            for (final item in <EvidenceProvider?>[null, ...current.providers])
              RadioListTile<String>(
                  contentPadding: EdgeInsets.zero,
                  title: Text(item?.id ?? '内置${current.kind.label}'),
                  subtitle: Text(_address(current, item)),
                  value: item?.id ?? '',
                  enabled: !locked),
          ])),
      if (provider != null && !expired) const Text('扩展供应商只能使用加密密钥。'),
      const SizedBox(height: 8),
    ];
  }

  List<Widget> hostFields(EvidenceConfiguration current) => [
        Text(current.kind.isOcr
            ? '从部署允许名单中选择一个 OCR 域名。部署凭据仅限名单首项，其他域名须使用加密密钥。'
            : '从部署允许名单中选择域名，至少选一个。网页读取无需凭据。'),
        if (current.allowedHosts.isEmpty) const Text('允许名单为空，请联系部署管理员。'),
        if (current.initial.hosts.any((h) => !current.allowedHosts.contains(h)))
          const Text('部署名单已收窄，失效域名已从编辑区移除，请核对后保存。'),
        // 不默认选中首项，也不在名单收窄时自动改投其他外部主机。
        if (current.kind.isOcr) ...[
          RadioGroup<String>(
              groupValue: hosts.singleOrNull,
              onChanged: (host) {
                if (host == null || hosts.contains(host)) return;
                edit(() {
                  // 切换接收方时清空为上一主机输入的明文及清除意图。
                  // 还未选择域名时输入的密钥没有绑定旧主机，首次选择可保留。
                  if (hosts.isNotEmpty) {
                    secret.clear();
                    clearKey = false;
                  }
                  hosts
                    ..clear()
                    ..add(host);
                });
              },
              child: Column(children: [
                for (final host in current.allowedHosts)
                  RadioListTile<String>(
                      contentPadding: EdgeInsets.zero,
                      title: Text(host),
                      value: host,
                      enabled: !locked),
              ])),
          if (hosts.isNotEmpty) Text('请求地址 ${_ocrEndpoint(hosts.single)}'),
          const SizedBox(height: 8),
        ] else
          for (final host in current.allowedHosts)
            CheckboxListTile(
                contentPadding: EdgeInsets.zero,
                title: Text(host),
                value: hosts.contains(host),
                onChanged: locked
                    ? null
                    : (v) => edit(() {
                          if (v == true) {
                            hosts.add(host);
                          } else {
                            hosts.remove(host);
                          }
                        })),
      ];

  String keyHint(EvidenceConfiguration current) {
    if (clearKey) return '保存时将删除草稿密钥。';
    if (current.requiresProviderKeyChange(provider)) {
      return '更换供应商后须填写新密钥或清除草稿密钥。';
    }
    if (current.requiresOcrKeyChange(hosts)) {
      return '更换域名后须填写新密钥或清除草稿密钥。';
    }
    return current.initial.hasKey ? '留空保留草稿密钥，填写则替换。' : '可先保存草稿，发布前需填写密钥。';
  }

  List<Widget> credentialFields(EvidenceConfiguration current) => [
        Text(
            '${current.deploymentKeyPresent ? '已挂载部署凭据' : '未挂载部署凭据'} · ${current.storageReady ? '密钥存储已就绪' : '密钥存储未就绪'}'),
        Wrap(spacing: 8, children: [
          for (final value in [Credential.deployment, Credential.vault])
            ChoiceChip(
                label: Text(value == Credential.deployment ? '部署凭据' : '加密密钥'),
                selected: credential == value,
                onSelected: locked ||
                        (value == Credential.deployment && provider != null)
                    ? null
                    : (selected) {
                        if (selected && value != credential) {
                          edit(() {
                            secret.clear();
                            credential = value;
                            clearKey = false;
                          });
                        }
                      }),
        ]),
        if (credential == Credential.vault)
          Padding(
              padding: const EdgeInsets.only(top: 12),
              child: TextField(
                  // 快照、供应商指纹或 OCR 主机变化都重建输入框，避免通过撤销
                  // 恢复上一接收方的明文。勾选清除后也不保留原撤销历史。
                  key: ValueKey(
                      (current, provider, hosts.singleOrNull, clearKey)),
                  controller: secret,
                  enabled: !locked && current.storageReady && !clearKey,
                  obscureText: true,
                  autocorrect: false,
                  enableSuggestions: false,
                  enableIMEPersonalizedLearning: false,
                  autofillHints: const [],
                  smartQuotesType: SmartQuotesType.disabled,
                  smartDashesType: SmartDashesType.disabled,
                  onChanged: (_) => edit(),
                  decoration: InputDecoration(
                      labelText: 'API 密钥（只写，不回显）',
                      helperMaxLines: 2,
                      helperText: keyHint(current)))),
        if (current.initial.hasKey)
          CheckboxListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('清除草稿密钥'),
              value: clearKey,
              onChanged: locked
                  ? null
                  : (v) => edit(() {
                        clearKey = v == true;
                        if (clearKey) secret.clear();
                      })),
      ];
}

const _ocrDisclosure = '用户授权后，系统逐页发送单页 PNG，每份 PDF 最多 32 页，可能按页收费。'
    '手动恢复须重新授权，可能重复计费。失败不会自动切换到本地识别，入库前须再次确认。';

String _ocrEndpoint(String host) =>
    ocrEndpointTemplate.replaceFirst('{host}', host);

String _serviceLabel(EvidenceConfiguration current) =>
    current.kind == EvidenceKind.search &&
            (current.providers.isNotEmpty ||
                current.draft?.provider != null ||
                current.published?.provider != null)
        ? '联网搜索'
        : current.kind.label;

String _address(EvidenceConfiguration current, EvidenceProvider? provider) {
  final endpoint = provider?.endpoint ?? current.builtinEndpoint;
  final fallback =
      current.endpointHost.isEmpty ? '内置地址未提供' : current.endpointHost;
  return '${provider?.adapter ?? current.kind.adapter}\n${endpoint ?? fallback}';
}

/// 只取该版本自身的端点。顶层地址始终属于内置服务，不能用于替代失效目标。
String _target(EvidenceConfiguration current, EvidenceProvider? provider) {
  final label = provider?.id ?? '内置${current.kind.label}';
  final status = current.providerExpired(provider) ? '（已失效）' : '';
  return '$label$status · ${_address(current, provider)}';
}

String _limitSummary(EvidenceLimits limits) {
  final price = switch (limits.unitCostFen) {
    null => '未定价 · 未设金额限制',
    0 => '单价 0 分（免费） · 每日预算 ${limits.dailyBudgetFen} 分',
    final cost => '单价 $cost 分/次 · 每日预算 ${limits.dailyBudgetFen} 分'
        '${limits.dailyBudgetFen == 0 ? '（阻止调用）' : ''}',
  };
  return '并发上限 ${limits.maxConcurrent} · 每日调用上限 ${limits.dailyCalls} 次\n$price';
}

String _summary(EvidenceConfiguration current, EvidenceConfig config) {
  final source = switch (config.credential) {
    Credential.deployment => '部署凭据',
    Credential.vault => config.hasKey ? '已保存加密密钥' : '缺少加密密钥',
    Credential.none => config.hosts.join('、'),
  };
  final target = switch (current.kind) {
    EvidenceKind.ocr => '\n${_ocrEndpoint(config.hosts.single)}',
    EvidenceKind.web => '',
    _ => '\n${_target(current, config.provider)}',
  };
  final runs = current.kind.isOcr
      ? '每企业每日页请求上限 ${config.runs} 次'
      : '决策每日 ${config.runs} 次';
  return '$source$target\n超时 ${config.timeout} 秒 · $runs'
      '${current.kind.hasScans ? ' · 自动情报 ${config.scans} 次' : ''}'
      '${current.usage == null ? '' : '\n${_limitSummary(config.limits)}'}';
}

class _Status extends StatelessWidget {
  final EvidenceConfiguration current;
  const _Status(this.current);

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final title = switch (current.state) {
      EvidenceState.deployment =>
        current.kind.isOcr ? '未发布 · 外部 OCR 未启用' : '沿用部署配置',
      EvidenceState.enabled => '已发布 · 版本 ${current.publishedVersion}',
      EvidenceState.disabled => '已停用 · 版本 ${current.publishedVersion}',
    };
    return Card(
        margin: const EdgeInsets.symmetric(vertical: 10),
        child: Padding(
            padding: const EdgeInsets.all(14),
            child:
                Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('当前生效设置', style: theme.textTheme.labelLarge),
              Text(title, style: theme.textTheme.titleMedium),
              if (current.published != null)
                Text(_summary(current, current.published!)),
              if (current.state == EvidenceState.disabled)
                const Text('保留已存草稿，不会自动恢复部署配置。'),
              const SizedBox(height: 8),
              if (current.providerExpired(current.published?.provider))
                Text('已发布的供应商已失效，请改选后重新发布或停用服务。',
                    style: TextStyle(color: theme.colorScheme.error)),
              Text('配置版本 ${current.version} · ${_serviceLabel(current)}'),
              if (current.kind.supportsProviders &&
                  current.state == EvidenceState.deployment)
                Text(_target(current, null))
              else if (!current.kind.supportsProviders &&
                  current.endpointHost.isNotEmpty)
                Text('部署主机 ${current.endpointHost}'),
              if (current.kind.isOcr) ...[
                const Text('外部 OCR 需明确发布、开启部署开关且企业在准入名单中，用户才能选择。'),
                if (current.published case final published?
                    when current.ocrTargetError(
                            published.hosts, published.credential) !=
                        null)
                  Text('已发布的域名或凭据与当前部署名单不匹配，请核对后重新发布。',
                      style: TextStyle(color: theme.colorScheme.error)),
                const Text(_ocrDisclosure),
              ] else
                const Text('发布后仍受部署开关、租户许可、域名名单和部署上限约束。未开启时不会调用。'),
              const Divider(height: 24),
              if (current.usage case final usage?) ...[
                Text('平台用量 · UTC ${usage.utcDay}',
                    style: theme.textTheme.labelLarge),
                Text('当前执行 ${usage.active} 个（含跨日未过期执行）'),
                Text('当日调用 ${usage.calls} 次 · 未定价 ${usage.unpriced} 次'),
                Text('当日不确定 ${usage.uncertain} 次（异常或过期）'),
                Text('当日预算占用 ${usage.estimatedFen} 分',
                    style: theme.textTheme.titleMedium),
                const Text('平台仅估算已定价的调用，含在途和不确定部分。此处不生成账单或实际扣款。发布不会重置当日用量。'),
              ] else
                const Text('旧版服务未返回平台用量和限额。可继续保存原有设置，升级服务后刷新即可配置预算。'),
            ])));
  }
}
