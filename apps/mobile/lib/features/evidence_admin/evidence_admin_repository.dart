import '../../core/api.dart';
import 'evidence_configuration.dart';

enum EvidenceAction { publish, disable }

/// Api 解开 data 信封。所有请求只发往当前平台，接入地址永不作为请求目标。
class EvidenceAdminRepository {
  final Api api;
  EvidenceAdminRepository(this.api);

  Future<bool> access() async {
    final value = await api.call('GET', '/admin/model-access');
    return value is Map && value['is_platform_admin'] == true;
  }

  String _path(EvidenceKind kind) =>
      '/admin/evidence/configurations/${kind.name}';

  Future<EvidenceConfiguration> read(EvidenceKind kind) async =>
      EvidenceConfiguration.parse(kind, await api.call('GET', _path(kind)));

  Future<EvidenceConfiguration> _write(EvidenceConfiguration current,
      String method, String suffix, Json body) async {
    final raw =
        await api.call(method, '${_path(current.kind)}$suffix', body: body);
    final next = EvidenceConfiguration.parse(current.kind, raw);
    // 操作期间可能有其他业务占用预算或跨过 UTC 零点，直接采用本次用量。
    // 已识别为新版的服务不能在写回时缺失统计，否则无法确认限额是否保留。
    if (next.version != current.version + 1 ||
        (current.usage != null && next.usage == null)) {
      throw const FormatException();
    }
    return next;
  }

  Future<EvidenceConfiguration> save(
      EvidenceConfiguration current, EvidenceDraft draft, String key) async {
    // 在构建含明文的请求前复核原快照和切换意图，避免直接调用仓储时
    // 漏发 provider、沿用旧密钥，或将部署凭据关联到扩展供应商。
    if (draft.validate(current, key) != null) throw const FormatException();
    final body = draft.body(current.version);
    if (key.isNotEmpty) body['api_key'] = key;
    try {
      final next = await _write(current, 'PUT', '', body);
      if (next.draft == null ||
          next.publishedVersion != current.publishedVersion ||
          next.state != current.state ||
          !_same(next.published, current.published) ||
          !_same(
              next.draft,
              draft.settings(
                  previousLimits: current.initial.limits,
                  hasKey: key.isNotEmpty ||
                      (!draft.clearKey && current.draft?.hasKey == true)))) {
        throw const FormatException();
      }
      return next;
    } finally {
      // 成功、异常、界面离开均清除 Dio 仍可能引用的临时请求体字段。
      body.remove('api_key');
    }
  }

  bool _same(EvidenceConfig? a, EvidenceConfig? b) =>
      a == null ? b == null : a.sameSettings(b) && a.hasKey == b?.hasKey;

  /// 操作只针对所见版本。停用可直接阻断部署，保留草稿且不能回退到部署。
  Future<EvidenceConfiguration> change(
      EvidenceConfiguration current, EvidenceAction action) async {
    final next = await _write(current, 'POST', '/${action.name}',
        {'version': current.version, 'confirmed': true});
    final publish = action == EvidenceAction.publish;
    if (next.publishedVersion != next.version ||
        !_same(next.draft, current.draft) ||
        next.state !=
            (publish ? EvidenceState.enabled : EvidenceState.disabled) ||
        !_same(next.published, publish ? current.draft : null)) {
      throw const FormatException();
    }
    return next;
  }

  /// 只认可同服务、同版本的离线合成回执。details 是自由文本，不能直接展示。
  Future<({int samples, int elapsed})> probe(
      EvidenceConfiguration current) async {
    final raw = await api.call('POST', '${_path(current.kind)}/probe',
        body: {'version': current.version});
    if (raw is! Map ||
        raw['kind'] != current.kind.name ||
        raw['version'] is! int ||
        raw['version'] != current.version ||
        raw['synthetic'] != true ||
        raw['passed'] != true ||
        raw['details'] is! String) {
      throw const FormatException();
    }
    return (
      samples: checkedInt(raw['sample_count'], 1),
      elapsed: checkedInt(raw['elapsed_ms'], 0)
    );
  }
}

/// 只映射稳定错误码。异常正文、请求编号及未知字段都可能夹带输入值。
String evidenceError(Object error) {
  if (error is FormatException) return '服务返回的配置或测试结果异常，请刷新核对。';
  if (error is ApiFailure && error.status == 401) return '登录已失效，请重新登录。';
  if (error is ApiFailure && error.status == 403) return '仅平台运营管理员可管理外部资料服务。';
  return switch (error is ApiFailure ? error.code : null) {
    'PLATFORM_ADMIN_REQUIRED' => '仅平台运营管理员可管理外部资料服务。',
    'EVIDENCE_VERSION_CONFLICT' => '配置已被其他管理员修改，请刷新核对后重新编辑。',
    'EVIDENCE_KEY_REQUIRED' => '缺少可用密钥，请核对部署凭据或填写加密密钥。',
    'EVIDENCE_KEY_CLEAR_REQUIRED' => '更换接收方须填写新密钥或清除草稿密钥。改用部署凭据时须明确清除。',
    'EVIDENCE_VAULT_UNAVAILABLE' => '密钥存储未就绪，请联系部署管理员。',
    'EVIDENCE_HOSTS_INVALID' => '域名不符合当前部署允许名单，请刷新后重新选择。',
    'EVIDENCE_PROVIDER_INVALID' => '供应商配置已失效，请刷新后重新选择供应商，并核对草稿密钥。',
    'EVIDENCE_CONFIG_INVALID' => '配置未通过校验，请核对凭据、超时、调用上限和预算。',
    'EVIDENCE_DRAFT_REQUIRED' => '请先保存草稿。',
    'EVIDENCE_PROBE_FAILED' => '离线合成测试未通过，请核对已保存的草稿。',
    _ => '操作结果未确认，请刷新核对当前状态，避免重复提交。',
  };
}
