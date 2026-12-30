import '../../core/api.dart';

enum SemanticPurpose {
  embedding('memory_embedding', '记忆嵌入', 'openai_embeddings'),
  rerank('memory_rerank', '记忆重排', 'generic_rerank_v1');

  final String value, label, protocol;
  const SemanticPurpose(this.value, this.label, this.protocol);
  bool get isEmbedding => this == embedding;
}

/// 只接收配置白名单；异常响应中的密钥、密文、尾号及任意扩展字段不进入状态。
class SemanticConfiguration {
  final SemanticPurpose purpose;
  final int version;
  final bool enabled, hasKey, storageReady;
  final String baseUrl, modelId, indexVersion, usageUnit;
  final int timeout, dimensions;
  SemanticConfiguration._(
      this.purpose,
      this.version,
      this.enabled,
      this.hasKey,
      this.storageReady,
      this.baseUrl,
      this.modelId,
      this.indexVersion,
      this.usageUnit,
      this.timeout,
      this.dimensions);

  factory SemanticConfiguration.parse(SemanticPurpose purpose, dynamic raw) {
    if (raw is! Map ||
        raw['purpose'] != purpose.value ||
        raw['version'] is! int ||
        (raw['version'] as int) < 0 ||
        raw['enabled'] is! bool ||
        raw['has_api_key'] is! bool ||
        raw['storage_ready'] is! bool) {
      throw const FormatException();
    }
    final version = raw['version'] as int;
    final config = raw['configuration'];
    if (config == null) {
      if (version != 0 ||
          raw['enabled'] == true ||
          raw['has_api_key'] == true) {
        throw const FormatException();
      }
      return SemanticConfiguration._(purpose, 0, false, false,
          raw['storage_ready'] as bool, '', '', '', 'token', 30, 0);
    }
    if (version == 0 ||
        config is! Map ||
        config['protocol'] != purpose.protocol ||
        config['base_url'] is! String ||
        config['model_id'] is! String ||
        config['timeout_seconds'] is! int ||
        !{'token', 'request'}.contains(config['usage_unit'])) {
      throw const FormatException();
    }
    final dimensions = config['dimensions'];
    final index = config['index_version'];
    if (purpose.isEmbedding
        ? dimensions is! int ||
            index is! String ||
            config['usage_unit'] != 'token'
        : dimensions != null || index != null) {
      throw const FormatException();
    }
    final result = SemanticConfiguration._(
        purpose,
        version,
        raw['enabled'] as bool,
        raw['has_api_key'] as bool,
        raw['storage_ready'] as bool,
        config['base_url'] as String,
        config['model_id'] as String,
        index as String? ?? '',
        config['usage_unit'] as String,
        config['timeout_seconds'] as int,
        dimensions as int? ?? 0);
    if (SemanticDraft.fromConfiguration(result).validate(result) != null) {
      throw const FormatException();
    }
    return result;
  }
}

/// 非秘密表单快照。Key 不存入草稿、模型、日志或持久存储，只在提交时临时传递。
class SemanticDraft {
  final String baseUrl, modelId, indexVersion, dimensions, timeout, usageUnit;
  final bool enabled, clearKey;
  const SemanticDraft(
      {required this.baseUrl,
      required this.modelId,
      required this.indexVersion,
      required this.dimensions,
      required this.timeout,
      required this.usageUnit,
      required this.enabled,
      required this.clearKey});
  factory SemanticDraft.fromConfiguration(SemanticConfiguration c) =>
      SemanticDraft(
          baseUrl: c.baseUrl,
          modelId: c.modelId,
          indexVersion: c.indexVersion,
          dimensions: c.dimensions == 0 ? '' : '${c.dimensions}',
          timeout: '${c.timeout}',
          usageUnit: c.usageUnit,
          enabled: c.enabled,
          clearKey: false);

  String? validate(SemanticConfiguration current, {String? key}) {
    final url = Uri.tryParse(baseUrl);
    if (baseUrl.length < 10 ||
        baseUrl.length > 500 ||
        url == null ||
        url.scheme != 'https' ||
        url.host.isEmpty ||
        url.userInfo.isNotEmpty ||
        url.hasQuery ||
        url.hasFragment ||
        baseUrl.trim() != baseUrl ||
        RegExp(r'\s').hasMatch(baseUrl)) {
      return '请填写不含账号、查询参数或片段的 HTTPS 接入地址；域名还须在部署允许名单中。';
    }
    final identifier = RegExp(r'^[A-Za-z0-9_.:-]{1,128}$');
    if (!identifier.hasMatch(modelId)) return '模型标识限 1–128 位字母、数字及 _.:-。';
    final seconds = int.tryParse(timeout);
    if (seconds == null || seconds < 5 || seconds > 60) {
      return '超时秒数须为 5–60 的整数。';
    }
    if (current.purpose.isEmbedding) {
      final count = int.tryParse(dimensions);
      if (!identifier.hasMatch(indexVersion)) {
        return '索引版本限 1–128 位字母、数字及 _.:-。';
      }
      if (count == null || count < 1 || count > 8192) {
        return '向量维度须为 1–8192 的整数。';
      }
      if (usageUnit != 'token') return '嵌入计量单位固定为 token。';
    } else if (!{'token', 'request'}.contains(usageUnit)) {
      return '请选择重排计量单位。';
    }
    // 解析读取结果时不检查写入密钥意图；提交时以服务端能力和现有密钥状态检查。
    if (key != null) {
      if (key.length > 4096 ||
          (key.isNotEmpty && !RegExp(r'^[!-~]+$').hasMatch(key))) {
        return '密钥不能含空格、换行或非 ASCII 字符，且不超过 4096 位。';
      }
      if (clearKey && key.isNotEmpty) return '新密钥和显式清除不能同时提交。';
      if (key.isNotEmpty && !current.storageReady) {
        return '服务端密钥存储未就绪，请联系部署管理员。';
      }
      if (enabled && (clearKey || (key.isEmpty && !current.hasKey))) {
        return '启用前请配置密钥；清除密钥时须同时停用配置。';
      }
      if (baseUrl != current.baseUrl &&
          current.hasKey &&
          key.isEmpty &&
          !clearKey) {
        return '更改接入地址须重新输入密钥，或停用并显式清除已有密钥。';
      }
    }
    return null;
  }

  Json body(SemanticConfiguration c) => {
        'version': c.version,
        'protocol': c.purpose.protocol,
        'base_url': baseUrl,
        'model_id': modelId,
        'timeout_seconds': int.parse(timeout),
        'usage_unit': usageUnit,
        'enabled': enabled,
        'clear_key': clearKey,
        if (c.purpose.isEmbedding) 'index_version': indexVersion,
        if (c.purpose.isEmbedding) 'dimensions': int.parse(dimensions),
      };
}

class SemanticAdminRepository {
  final Api api;
  SemanticAdminRepository(this.api);
  Future<bool> access() async {
    final value = await api.call('GET', '/admin/model-access');
    return value is Map && value['is_platform_admin'] == true;
  }

  String path(SemanticPurpose purpose) =>
      '/admin/semantic/configurations/${purpose.value}';
  Future<SemanticConfiguration> read(SemanticPurpose purpose) async =>
      SemanticConfiguration.parse(
          purpose, await api.call('GET', path(purpose)));
  Future<SemanticConfiguration> save(
          SemanticPurpose purpose, Json body) async =>
      SemanticConfiguration.parse(
          purpose, await api.call('PUT', path(purpose), body: body));
}

String semanticAdminError(Object error) {
  var message = '配置请求未完成，请刷新核对当前状态后再操作。';
  if (error is FormatException) message = '配置响应不完整，请刷新；不要重复提交。';
  if (error is ApiFailure) {
    message = switch (error.code) {
      'SEMANTIC_VERSION_CONFLICT' => '配置已被其他管理员修改，请刷新并核对后重新编辑。',
      'SEMANTIC_ENDPOINT_NOT_ALLOWED' => '接入地址未获允许，请核对 HTTPS 地址及部署域名允许名单。',
      'SEMANTIC_KEY_REENTRY_REQUIRED' => '更改接入地址须重新输入密钥，或停用并显式清除已有密钥。',
      'SEMANTIC_VAULT_UNAVAILABLE' => '服务端密钥存储未就绪，请联系部署管理员。',
      'SEMANTIC_KEY_REQUIRED' => '启用前请先配置密钥。',
      _ => switch (error.status) {
          401 => '登录已失效，请重新登录。',
          403 => '仅平台运营管理员可管理嵌入与重排配置。',
          409 => '配置版本已变化，请刷新后重新编辑。',
          422 => '配置未通过校验，请核对协议、地址、模型标识和参数。',
          _ => message,
        },
    };
    final request = error.requestId;
    if (request != null &&
        RegExp(r'^[A-Za-z0-9._:-]{1,100}$').hasMatch(request)) {
      message += '\n请求编号：$request';
    }
  }
  return message;
}
