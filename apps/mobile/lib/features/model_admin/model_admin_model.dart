import 'dart:math';
import 'package:flutter/foundation.dart';
import '../../core/api.dart';

/// 平台控制面统一使用data信封及当前登录会话，服务端逐请求强制鉴权。
/// 不读写Vault，不保留输入Key，不打印请求；保存配置不会调用第三方。
class ModelAdminRepository {
  final Api api;
  ModelAdminRepository(this.api);
  Future<bool> access() async {
    final result = await api.call('GET', '/admin/model-access');
    return result is Map && result['is_platform_admin'] == true;
  }

  Future<dynamic> get(String suffix, {Json? query}) =>
      api.call('GET', '/admin/models$suffix', query: query);
  Future<dynamic> write(String method, String suffix, Json values,
          {String? intent}) =>
      api.call(method, '/admin/models$suffix',
          body: values, idempotencyKey: intent);
}

/// 输出字段由协议约束；catalog 的推荐值仅用于新建和主动切换，不能覆盖
/// 已保存的合法配置。未知或跨协议推荐回退到协议允许值，由服务端最终校验。
List<String> outputLimitFields(String protocol) => switch (protocol) {
      'openai_chat' => const ['max_tokens', 'max_completion_tokens'],
      'openai_responses' => const ['max_output_tokens'],
      _ => const ['max_tokens'],
    };

String recommendedOutputLimitField(Json preset, String protocol) {
  final allowed = outputLimitFields(protocol);
  final recommended = preset['default_output_limit_field'];
  return recommended is String && allowed.contains(recommended)
      ? recommended
      : allowed.first;
}

String adminError(Object error) {
  final status = error is ApiFailure ? error.status : null;
  final text = switch (status) {
    401 => '登录已失效，请重新登录',
    403 => '仅平台运营管理员可管理模型接入',
    409 => '配置已变更或仍被默认配置使用，请刷新后重新确认',
    422 => '配置未通过校验，请核对端点、协议、参数和部署允许名单',
    429 => '测试任务较多，请稍后重试',
    503 => '管理服务或密钥存储尚未就绪，请联系部署管理员',
    _ => '操作暂未完成，请刷新核对后重试',
  };
  final id = error is ApiFailure ? error.requestId : null;
  return '$text${id != null && RegExp(r'^[A-Za-z0-9._:-]{1,100}$').hasMatch(id) ? '\n请求编号：$id' : ''}';
}

/// 一次明确确认产生一个诊断意图；网络结果未知时保留该键供人工重试，
/// 不自动重放、不轮询厂商。改变配置版本/模式必须重新确认并产生新键。
class DiagnosticIntent {
  final String profileId, mode, key;
  final int version;
  const DiagnosticIntent(this.profileId, this.version, this.mode, this.key);
}

class ModelAdminModel extends ChangeNotifier {
  final ModelAdminRepository repository;
  bool allowed = false, loading = false, busy = false, historyLoading = false;
  bool liveTestsEnabled = false, storageReady = false, _closed = false;
  String? error, historyError;
  List<Json> presets = [], profiles = [], diagnostics = [];
  Json routing = {'version': 1, 'default_profile_id': null};
  int offset = 0, total = 0, _historyGeneration = 0;
  String? profileFilter;
  DiagnosticIntent? pendingIntent;
  static const pageSize = 20;
  ModelAdminModel(this.repository);
  bool get canPrevious => offset > 0 && !historyLoading;
  bool get canNext => offset + pageSize < total && !historyLoading;
  bool isDefault(Json profile) =>
      routing['default_profile_id'] == profile['id'];
  void signal() {
    if (!_closed) notifyListeners();
  }

  static List<Json> maps(dynamic data) => data is List
      ? data.whereType<Map>().map((e) => Json.from(e)).toList()
      : throw const FormatException();

  Future<void> readProfiles() async {
    final data = await repository.get('');
    if (_closed) return;
    if (data is! Map || data['routing'] is! Map) throw const FormatException();
    // 只保存公开配置白名单；即使异常服务返回额外Key字段也不进入Model。
    const fields = [
      'id',
      'version',
      'name',
      'vendor',
      'protocol',
      'base_url',
      'model_id',
      'enabled',
      'output_limit_field',
      'configured_tpm',
      'configured_rpm',
      'timeout_seconds',
      'has_api_key',
      'updated_at'
    ];
    profiles = maps(data['items'])
        .map((p) => <String, dynamic>{for (final key in fields) key: p[key]})
        .toList();
    routing = Json.from(data['routing']);
    liveTestsEnabled = data['live_tests_enabled'] == true;
    storageReady = data['storage_ready'] == true;
  }

  Future<void> load() async {
    if (loading || _closed) return;
    loading = true;
    error = null;
    signal();
    try {
      final granted = await repository.access();
      if (_closed) return;
      allowed = granted;
      if (!allowed) {
        profiles = [];
        presets = [];
        diagnostics = [];
        error = '仅平台运营管理员可管理模型接入';
        return;
      }
      final catalog = await repository.get('/catalog');
      if (_closed) return;
      presets = maps(catalog['presets']);
      await readProfiles();
      await loadHistory();
    } catch (e) {
      if (!_closed) {
        error = adminError(e);
        if (e is ApiFailure && [401, 403].contains(e.status)) {
          allowed = false;
          profiles = [];
          presets = [];
          diagnostics = [];
        }
      }
    } finally {
      if (!_closed) {
        loading = false;
        signal();
      }
    }
  }

  /// 历史只读分页，筛选变化使旧请求失效；不把失败页伪装成空记录。
  Future<void> loadHistory(
      {int? at, String? filter, bool changeFilter = false}) async {
    if (_closed || !allowed) return;
    if (changeFilter) {
      profileFilter = filter;
      offset = 0;
    }
    if (at != null) offset = at;
    final generation = ++_historyGeneration;
    historyLoading = true;
    historyError = null;
    signal();
    try {
      final data = await repository.get('/diagnostics', query: {
        'profile_id': profileFilter,
        'offset': offset,
        'limit': pageSize
      });
      if (_closed || generation != _historyGeneration) return;
      diagnostics = maps(data['items']);
      total = data['total'] as int;
    } catch (e) {
      if (!_closed && generation == _historyGeneration) {
        historyError = adminError(e);
      }
    } finally {
      if (!_closed && generation == _historyGeneration) {
        historyLoading = false;
        signal();
      }
    }
  }

  Future<bool> mutate(Future<void> Function() action) async {
    if (busy || !allowed || _closed) return false;
    busy = true;
    error = null;
    signal();
    try {
      await action();
      if (_closed) return false;
      await readProfiles();
      return !_closed;
    } catch (e) {
      if (!_closed) {
        error = adminError(e);
        if (e is ApiFailure && [401, 403].contains(e.status)) {
          allowed = false;
          profiles = [];
          diagnostics = [];
          presets = [];
        }
      }
      return false;
    } finally {
      if (!_closed) {
        busy = false;
        signal();
      }
    }
  }

  Future<bool> save(Json values, {Json? profile}) async {
    try {
      return await mutate(() async {
        await repository.write(
            profile == null ? 'POST' : 'PUT',
            profile == null
                ? ''
                : '/${Uri.encodeComponent(profile['id'] as String)}',
            {...values, if (profile != null) 'version': profile['version']});
      });
    } finally {
      // 输入只为本次HTTP调用存在；失败也不形成可持久化或自动重放的Key草稿。
      values.remove('api_key');
    }
  }

  Future<bool> setDefault(String? id) => mutate(() async {
        await repository.write('PUT', '/routing',
            {'version': routing['version'], 'default_profile_id': id});
      });
  Future<bool> delete(Json profile) async {
    if (isDefault(profile)) {
      error = '请先更换或取消默认模型';
      signal();
      return false;
    }
    return mutate(() async {
      await repository.write(
          'POST',
          '/${Uri.encodeComponent(profile['id'])}/delete',
          {'version': profile['version']});
    });
  }

  DiagnosticIntent newIntent(Json profile, String mode) {
    final random = Random.secure();
    final key =
        'mobile-${DateTime.now().microsecondsSinceEpoch}-${List.generate(16, (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0')).join()}';
    return DiagnosticIntent(profile['id'], profile['version'], mode, key);
  }

  Future<bool> diagnose(DiagnosticIntent intent) async {
    final success = await mutate(() async {
      pendingIntent = intent;
      await repository.write(
          'POST',
          '/${Uri.encodeComponent(intent.profileId)}/diagnostics',
          {
            'version': intent.version,
            'mode': intent.mode,
            'confirm_external': true
          },
          intent: intent.key);
      pendingIntent = null;
      await loadHistory(at: 0);
    });
    return success;
  }

  @override
  void dispose() {
    _closed = true;
    _historyGeneration++;
    pendingIntent = null;
    super.dispose();
  }
}
