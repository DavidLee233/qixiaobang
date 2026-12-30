import '../../core/api.dart';

enum EvidenceKind {
  search('博查搜索', 'bocha_v1'),
  web('受控网页', 'public_web'),
  document('MinerU PDF', 'mineru_v4'),
  ocr('外部 OCR', 'ocr_json_v1');

  const EvidenceKind(this.label, this.adapter);
  final String label, adapter;
  bool get isWeb => this == web;
  bool get isOcr => this == ocr;
  bool get usesHosts => isWeb || isOcr;
  bool get supportsProviders => this == search || this == document;
  // 仅搜索和网页参与自动情报。PDF 和 OCR 使用同一份配置协议，
  // daily_scans 必须保留固定值 24，不能把它解释为可识别的页数。
  bool get hasScans => this == search || isWeb;
}

/// 只接受平台约定的模板。替换后的地址仅供运营者核对，手机不向该地址发请求。
const ocrEndpointTemplate = 'https://{host}/v1/ocr';

enum EvidenceState { deployment, enabled, disabled }

enum Credential { deployment, vault, none }

/// 名单、草稿、发布版各自携带完整快照。记录按四个字段比较，不能仅凭同名 ID
/// 认定接收方未变。即使地址相同，部署更新 stamp 也会使原密钥绑定失效。
typedef EvidenceProvider = ({
  String id,
  String adapter,
  String endpoint,
  String stamp,
});

/// 地址仅用于核对和原样回传。按协议匹配原始路径，防止 Uri 规范化掩盖
/// 多余路径、转义或点段。拒绝用户信息、查询和片段，避免在页面回显秘密。
bool _validEndpoint(EvidenceKind kind, String adapter, String endpoint) {
  final path = switch ((kind, adapter)) {
    (EvidenceKind.search, 'bocha_v1') => '/v1/web-search',
    (EvidenceKind.search, 'search_json_v1') => '/v1/search',
    (EvidenceKind.document, 'mineru_v4') => '/api/v4',
    _ => null,
  };
  if (path == null || !endpoint.endsWith(path)) return false;
  final origin = endpoint.substring(0, endpoint.length - path.length);
  if (!RegExp(r'^https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?$').hasMatch(origin)) {
    return false;
  }
  final uri = Uri.tryParse(endpoint);
  return uri != null &&
      uri.port > 0 &&
      uri.port <= 65535 &&
      uri.host.length <= 253 &&
      uri.host.split('.').every((label) =>
          RegExp(r'^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$').hasMatch(label));
}

EvidenceProvider _provider(EvidenceKind kind, dynamic raw) {
  if (raw is! Map || raw.length != 4) throw const FormatException();
  final id = raw['id'];
  final adapter = raw['adapter'];
  final endpoint = raw['endpoint'];
  final stamp = raw['stamp'];
  if (id is! String ||
      !RegExp(r'^[a-z][a-z0-9-]{0,31}$').hasMatch(id) ||
      adapter is! String ||
      endpoint is! String ||
      !_validEndpoint(kind, adapter, endpoint) ||
      stamp is! String ||
      !RegExp(r'^[a-f0-9]{64}$').hasMatch(stamp)) {
    throw const FormatException();
  }
  return (id: id, adapter: adapter, endpoint: endpoint, stamp: stamp);
}

List<EvidenceProvider> _providers(EvidenceKind kind, Map raw) {
  if (!raw.containsKey('providers')) return const [];
  final entries = raw['providers'];
  if (entries is! List || !kind.supportsProviders) {
    throw const FormatException();
  }
  final ids = <String>{};
  return List.unmodifiable(entries.map((entry) {
    final value = _provider(kind, entry);
    if (!ids.add(value.id)) throw const FormatException();
    return value;
  }));
}

int checkedInt(dynamic value, int min, [int? max]) {
  if (value is! int || value < min || (max != null && value > max)) {
    throw const FormatException();
  }
  return value;
}

/// 同一能力在全平台共享一份限额。用值相等比较两个版本，避免只核对原任务上限，
/// 漏掉回执中被改写的单价或预算。金额始终用整数分，未定价和零单价含义不同。
typedef EvidenceLimits = ({
  int maxConcurrent,
  int dailyCalls,
  int? unitCostFen,
  int? dailyBudgetFen,
});

const EvidenceLimits defaultEvidenceLimits = (
  maxConcurrent: 4,
  dailyCalls: 1000,
  unitCostFen: null,
  dailyBudgetFen: null,
);

EvidenceLimits _limits(dynamic raw) {
  if (raw is! Map ||
      !raw.containsKey('unit_cost_fen') ||
      !raw.containsKey('daily_budget_fen')) {
    throw const FormatException();
  }
  final cost = raw['unit_cost_fen'];
  final budget = raw['daily_budget_fen'];
  if ((cost == null) != (budget == null)) throw const FormatException();
  return (
    maxConcurrent: checkedInt(raw['max_concurrent'], 1, 32),
    dailyCalls: checkedInt(raw['daily_calls'], 1, 100000),
    unitCostFen: cost == null ? null : checkedInt(cost, 0, 1000000),
    dailyBudgetFen: budget == null ? null : checkedInt(budget, 0, 1000000000),
  );
}

/// 用量是服务器读取时的快照，独立于草稿、发布代次和手机日期。跨日执行仍占并发，
/// active 可以大于当日 calls。历史单价可能不同，不用当前价格反推占用或账单。
class EvidenceUsage {
  final String utcDay;
  final int active, calls, estimatedFen, unpriced, uncertain;

  const EvidenceUsage._(this.utcDay, this.active, this.calls, this.estimatedFen,
      this.unpriced, this.uncertain);

  factory EvidenceUsage.parse(dynamic raw) {
    if (raw is! Map) throw const FormatException();
    final day = raw['utc_day'];
    if (day is! String ||
        !RegExp(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$').hasMatch(day) ||
        day.startsWith('0000') ||
        DateTime.tryParse('${day}T00:00:00Z')
                ?.toIso8601String()
                .split('T')
                .first !=
            day) {
      throw const FormatException();
    }
    return EvidenceUsage._(
        day,
        checkedInt(raw['active'], 0),
        checkedInt(raw['calls'], 0),
        checkedInt(raw['estimated_fen'], 0),
        checkedInt(raw['unpriced'], 0),
        checkedInt(raw['uncertain'], 0));
  }
}

List<String> _hosts(dynamic raw, EvidenceKind kind) {
  if (raw is! List || (!kind.usesHosts && raw.isNotEmpty)) {
    throw const FormatException();
  }
  final hosts = <String>{};
  for (final host in raw) {
    if (host is! String ||
        !RegExp(r'^[a-zA-Z0-9.-]+$').hasMatch(host) ||
        !hosts.add(host)) {
      throw const FormatException();
    }
  }
  return List.unmodifiable(hosts);
}

/// 草稿和发布版各有自己的密钥标记。任何额外密钥、密文、尾号都不进入模型。
class EvidenceConfig {
  final Credential credential;
  final EvidenceProvider? provider;
  final bool hasKey;
  final int timeout, runs, scans;
  final List<String> hosts;
  final EvidenceLimits limits;

  const EvidenceConfig(
      {required this.credential,
      this.provider,
      this.hasKey = false,
      this.timeout = 8,
      this.runs = 1000,
      this.scans = 24,
      this.limits = defaultEvidenceLimits,
      this.hosts = const []});

  factory EvidenceConfig.parse(EvidenceKind kind, dynamic raw) {
    if (raw is! Map || raw['has_api_key'] is! bool) {
      throw const FormatException();
    }
    final credential = switch (raw['credential']) {
      'none' when kind.isWeb => Credential.none,
      'deployment' when !kind.isWeb => Credential.deployment,
      'vault' when !kind.isWeb => Credential.vault,
      _ => throw const FormatException(),
    };
    final hosts = _hosts(raw['hosts'], kind);
    // 已下架的合法快照也要保留，以便用户识别原目标并停用。名单准入只在
    // 编辑、测试和发布时判断，绝不能用同 ID 的新条目覆盖旧版。
    final provider =
        raw['provider'] == null ? null : _provider(kind, raw['provider']);
    if (provider != null && credential != Credential.vault) {
      throw const FormatException();
    }
    // 部署可提供多个候选域名，但每份 OCR 草稿和发布版必须各自指向唯一主机。
    // 历史域名可能已被移出名单，仍需保留以便核对旧版和停用，编辑时再校验准入。
    if ((kind.isWeb && hosts.isEmpty) ||
        (kind.isOcr && hosts.length != 1) ||
        (credential != Credential.vault && raw['has_api_key'] == true)) {
      throw const FormatException();
    }
    return EvidenceConfig(
        credential: credential,
        provider: provider,
        hasKey: raw['has_api_key'] as bool,
        timeout: checkedInt(raw['timeout_seconds'], 1, 8),
        runs: checkedInt(raw['daily_runs'], 1, 1000),
        scans: checkedInt(raw['daily_scans'], kind.hasScans ? 1 : 24, 24),
        limits: raw.containsKey('limits')
            ? _limits(raw['limits'])
            : defaultEvidenceLimits,
        hosts: hosts);
  }

  bool sameSettings(EvidenceConfig? other) =>
      other != null &&
      provider == other.provider &&
      credential == other.credential &&
      timeout == other.timeout &&
      runs == other.runs &&
      scans == other.scans &&
      limits == other.limits &&
      hosts.length == other.hosts.length &&
      hosts.toSet().containsAll(other.hosts);
}

/// version 用于所有并发检查。published_version 仅表示最近一次发布或停用，
/// 保存草稿后也必须继续展示服务端返回的原生效版本。
class EvidenceConfiguration {
  final EvidenceKind kind;
  final int version, publishedVersion;
  final EvidenceState state;
  final String endpointHost;
  final String? builtinEndpoint;
  final List<EvidenceProvider> providers;
  final bool storageReady, deploymentKeyPresent;
  final List<String> allowedHosts;
  final EvidenceConfig? draft, published;
  final EvidenceUsage? usage;

  const EvidenceConfiguration._(
      this.kind,
      this.version,
      this.publishedVersion,
      this.state,
      this.endpointHost,
      this.builtinEndpoint,
      this.providers,
      this.storageReady,
      this.deploymentKeyPresent,
      this.allowedHosts,
      this.draft,
      this.published,
      this.usage);

  EvidenceConfig get initial =>
      draft ??
      EvidenceConfig(
          credential: kind.isWeb ? Credential.none : Credential.deployment);

  /// QXB_OCR_HOSTS 的顺序有业务含义，不能排序或把当前选择移到首位。
  /// QXB_OCR_KEY_FILE 仅供首项使用，其他目标必须使用平台密钥库。
  /// 保存和发布前均以本次快照复核，最终仍由服务端按最新部署名单裁决。
  String? ocrTargetError(Iterable<String> hosts, Credential credential) {
    if (!kind.isOcr) return null;
    if (hosts.length != 1 || !allowedHosts.contains(hosts.single)) {
      return '请从部署允许名单中选择一个 OCR 域名。';
    }
    if (credential == Credential.deployment &&
        hosts.single != allowedHosts.first) {
      return '部署凭据仅限名单首项，请改用加密密钥或选择首个域名。';
    }
    return null;
  }

  bool providerExpired(EvidenceProvider? value) =>
      value != null && !providers.contains(value);

  bool requiresProviderKeyChange(EvidenceProvider? value) =>
      initial.hasKey && initial.provider != value;

  String? get draftTargetError {
    if (providerExpired(draft?.provider)) {
      return '草稿供应商已失效，请重新选择并保存，或停用服务。';
    }
    return draft == null
        ? null
        : ocrTargetError(draft!.hosts, draft!.credential);
  }

  /// 加密密钥只属于保存时的接收方。旧域名被移出名单时，也要用原草稿
  /// 比较，不能以编辑区过滤后的空选项为依据复用原密钥。
  bool requiresOcrKeyChange(Iterable<String> hosts) =>
      kind.isOcr && initial.hasKey && !hosts.contains(initial.hosts.single);

  factory EvidenceConfiguration.parse(EvidenceKind kind, dynamic raw) {
    if (raw is! Map ||
        raw['kind'] != kind.name ||
        raw['adapter'] != kind.adapter ||
        raw['endpoint'] is! String ||
        (kind.isWeb && raw['endpoint'] != '') ||
        (kind.isOcr && raw['endpoint'] != ocrEndpointTemplate) ||
        raw['storage_ready'] is! bool ||
        raw['deployment_key_present'] is! bool ||
        !raw.containsKey('draft') ||
        !raw.containsKey('published')) {
      throw const FormatException();
    }
    final version = checkedInt(raw['version'], 0);
    final publishedVersion = checkedInt(raw['published_version'], 0, version);
    final state = switch (raw['state']) {
      'deployment' when publishedVersion == 0 => EvidenceState.deployment,
      'enabled' when publishedVersion > 0 => EvidenceState.enabled,
      'disabled' when publishedVersion > 0 => EvidenceState.disabled,
      _ => throw const FormatException(),
    };
    if ((raw['published'] != null) != (state == EvidenceState.enabled) ||
        (version == 0 && raw['draft'] != null)) {
      throw const FormatException();
    }
    // 顶层始终是内置目标。仅白名单路径可完整展示，旧响应仍按原规则提取主机。
    // OCR 模板没有实际主机，草稿和发布版可能选了不同域名，不能共用一个显示值。
    final endpoint =
        kind.isOcr ? null : Uri.tryParse(raw['endpoint'] as String);
    final host = endpoint != null &&
            endpoint.scheme == 'https' &&
            endpoint.userInfo.isEmpty &&
            RegExp(r'^[a-zA-Z0-9.-]+$').hasMatch(endpoint.host)
        ? endpoint.host
        : '';
    // 旧服务完全不返回用量和限额，不把缺失的统计伪装成零。新版回执必须完整，
    // 否则不能把损坏的已定价配置视为可不设金额限制的草稿。
    final usage =
        raw.containsKey('usage') ? EvidenceUsage.parse(raw['usage']) : null;
    EvidenceConfig? config(String field) {
      final value = raw[field];
      if (value == null) return null;
      if (value is! Map || value.containsKey('limits') != (usage != null)) {
        throw const FormatException();
      }
      return EvidenceConfig.parse(kind, value);
    }

    return EvidenceConfiguration._(
        kind,
        version,
        publishedVersion,
        state,
        host,
        _validEndpoint(kind, kind.adapter, raw['endpoint'])
            ? raw['endpoint'] as String
            : null,
        _providers(kind, raw),
        raw['storage_ready'] as bool,
        raw['deployment_key_present'] as bool,
        _hosts(raw['allowed_hosts'], kind),
        config('draft'),
        config('published'),
        usage);
  }
}

/// 四个输入一起出现。空字符串仅在两个金额框同时留空时转为显式 null。
/// 保留原文用于脏检查和校验，不能把小数、符号或复制来的空格过滤成另一个金额。
typedef EvidenceLimitInput = ({
  String maxConcurrent,
  String dailyCalls,
  String unitCostFen,
  String dailyBudgetFen,
});

extension EvidenceLimitFields on EvidenceLimits {
  EvidenceLimitInput get input => (
        maxConcurrent: '$maxConcurrent',
        dailyCalls: '$dailyCalls',
        unitCostFen: unitCostFen?.toString() ?? '',
        dailyBudgetFen: dailyBudgetFen?.toString() ?? '',
      );

  Json toJson() => {
        'max_concurrent': maxConcurrent,
        'daily_calls': dailyCalls,
        'unit_cost_fen': unitCostFen,
        'daily_budget_fen': dailyBudgetFen,
      };
}

/// 编辑值不保存密钥。只在提交校验和一次 PUT 中使用原始输入，禁止修剪或截断。
class EvidenceDraft {
  final Credential credential;
  final EvidenceProvider? provider;
  // 仅从自定义草稿主动切回内置时发送 null。缺少选择意图的旧表单
  // 不能把自定义目标覆盖成内置，也不能把输入的密钥交给另一接收方。
  final bool switchToBuiltin;
  final String timeout, runs, scans;
  final List<String> hosts;
  final bool clearKey;
  final EvidenceLimitInput? limits;
  EvidenceDraft(
      {required this.credential,
      this.provider,
      this.switchToBuiltin = false,
      required this.timeout,
      required this.runs,
      required this.scans,
      required Iterable<String> hosts,
      this.limits,
      this.clearKey = false})
      : hosts = List.unmodifiable(hosts);

  bool _valid(String value, int max, {int min = 1}) {
    final n = int.tryParse(value);
    return RegExp(r'^[0-9]+$').hasMatch(value) &&
        n != null &&
        n >= min &&
        n <= max;
  }

  String? _validateLimits(EvidenceConfiguration current) {
    final fields = limits;
    if (fields == null) return null;
    if (current.usage == null) return '旧版服务不支持修改平台限额，请升级后刷新。';
    if (!_valid(fields.maxConcurrent, 32)) return '最大并发数须为 1–32 的整数。';
    if (!_valid(fields.dailyCalls, 100000)) return '每日调用上限须为 1–100000 的整数。';
    if (fields.unitCostFen.isEmpty != fields.dailyBudgetFen.isEmpty) {
      return '单价和每日预算须同时填写或同时留空。';
    }
    if (fields.unitCostFen.isEmpty) {
      return current.draft?.limits.unitCostFen == null
          ? null
          : '草稿已定价，不能清空单价和每日预算。';
    }
    if (!_valid(fields.unitCostFen, 1000000, min: 0)) {
      return '单价须为 0–1000000 的整数，单位为分。';
    }
    if (!_valid(fields.dailyBudgetFen, 1000000000, min: 0)) {
      return '每日预算须为 0–1000000000 的整数，单位为分。';
    }
    return null;
  }

  String? validate(EvidenceConfiguration current, String key) {
    if (switchToBuiltin !=
            (current.initial.provider != null && provider == null) ||
        current.providerExpired(provider)) {
      return '供应商已失效或未明确选择，请重新选择后保存。';
    }
    if (provider != null && credential != Credential.vault) {
      return '扩展供应商只能使用加密密钥。';
    }
    if (current.requiresProviderKeyChange(provider) &&
        key.isEmpty &&
        !clearKey) {
      return '更换供应商后，请填写新密钥或明确勾选清除草稿密钥。';
    }
    if (!_valid(timeout, 8)) return '超时须为 1–8 秒的整数。';
    if (!_valid(runs, 1000)) {
      return current.kind.isOcr
          ? '每企业每日页请求上限须为 1–1000 的整数。'
          : '每日决策任务上限须为 1–1000 的整数。';
    }
    if (!_valid(scans, 24) || (!current.kind.hasScans && scans != '24')) {
      if (current.kind.isOcr) return 'OCR 的保留字段须为 24，请刷新后重新编辑。';
      return '每日自动情报上限须为 1–24 的整数。';
    }
    final invalid = _validateLimits(current);
    if (invalid != null) return invalid;
    if (current.kind.isWeb) {
      // 部署名单可能在保存后缩小，旧域名不能随表单重新提交。
      if (hosts.length > 20) return '最多选择 20 个域名。';
      if (hosts.isEmpty ||
          hosts.toSet().length != hosts.length ||
          !current.allowedHosts.toSet().containsAll(hosts)) {
        return '请从部署允许名单中至少选择一个域名。';
      }
      return credential == Credential.none && key.isEmpty && !clearKey
          ? null
          : '受控网页无需凭据。';
    }
    // OCR 同时要求名单内单一域名和凭据。核对目标后继续走共享的密钥校验，
    // 避免像网页一样提前返回，绕过部署凭据切换时的显式清除和密钥库检查。
    final targetError = current.ocrTargetError(hosts, credential);
    if (targetError != null) return targetError;
    if ((!current.kind.usesHosts && hosts.isNotEmpty) ||
        credential == Credential.none) {
      return '请核对凭据和域名设置。';
    }
    final hasKey = current.draft?.hasKey == true;
    if (credential == Credential.deployment) {
      if (key.isNotEmpty) return '使用部署凭据时不能提交新密钥。';
      if (hasKey && !clearKey) return '切换到部署凭据前，请明确勾选清除草稿密钥。';
    } else {
      if (current.requiresOcrKeyChange(hosts) && key.isEmpty && !clearKey) {
        return '更换 OCR 域名后，请填写新密钥或明确勾选清除草稿密钥。';
      }
      if (clearKey && key.isNotEmpty) return '不能同时清除和填写新密钥。';
      if (key.isNotEmpty && !current.storageReady) return '密钥存储未就绪，请联系部署管理员。';
      if (key.length > 4096 || RegExp(r'[^!-~]').hasMatch(key)) {
        return '密钥限 1–4096 位可见 ASCII 字符，不含空格或换行。';
      }
    }
    return null;
  }

  EvidenceLimits? get _parsedLimits {
    final fields = limits;
    if (fields == null) return null;
    return (
      maxConcurrent: int.parse(fields.maxConcurrent),
      dailyCalls: int.parse(fields.dailyCalls),
      unitCostFen:
          fields.unitCostFen.isEmpty ? null : int.parse(fields.unitCostFen),
      dailyBudgetFen: fields.dailyBudgetFen.isEmpty
          ? null
          : int.parse(fields.dailyBudgetFen),
    );
  }

  /// 旧 PUT 整组省略时，服务端保留原草稿限额，首次保存才取默认值。
  EvidenceConfig settings(
          {required bool hasKey, required EvidenceLimits previousLimits}) =>
      EvidenceConfig(
          credential: credential,
          provider: provider,
          timeout: int.parse(timeout),
          runs: int.parse(runs),
          scans: int.parse(scans),
          limits: _parsedLimits ?? previousLimits,
          hosts: hosts,
          hasKey: hasKey);

  Json body(int version) => {
        'version': version,
        if (provider case final value?)
          'provider': {
            'id': value.id,
            'adapter': value.adapter,
            'endpoint': value.endpoint,
            'stamp': value.stamp,
          }
        else if (switchToBuiltin)
          'provider': null,
        'credential': credential.name,
        'timeout_seconds': int.parse(timeout),
        'daily_runs': int.parse(runs),
        'daily_scans': int.parse(scans),
        'hosts': hosts,
        if (_parsedLimits case final value?) 'limits': value.toJson(),
        if (clearKey) 'clear_key': true,
      };
}
