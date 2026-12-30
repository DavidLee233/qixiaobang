import 'dart:convert';
import 'package:dio/dio.dart';
import '../../core/api.dart';
import '../../core/private_identity_scope.dart';
import '../../core/resource.dart';
import '../decision/voice_input_model.dart';
import '../decision/voice_recovery_repository.dart';

/// 字段已明确接收后才清理原ASR定位；取消、旧键或新意图绝不能被误删。
Future<bool> consumeCompanyVoice(Api api, String field, VoiceFieldResult result,
    {required bool Function() active,
    VoiceRecoveryStorage storage = const SecureVoiceRecoveryStorage()}) async {
  if (result.purpose != 'company.$field' || !active()) return false;
  try {
    final recovery = VoiceRecoveryRepository(api,
        active: active, storage: storage, purpose: result.purpose);
    final intent = await recovery.read();
    if (intent == null ||
        intent.requestKey != result.requestKey ||
        intent.taskId != result.taskId) {
      return false;
    }
    await recovery.forget();
    return active();
  } catch (_) {
    return false;
  }
}

/// 档案端口只读写既有业务接口和本人分区草稿，不执行录音、ASR或模型调用。
abstract interface class CompanyEditorBackend {
  bool get active;
  Future<Json> readDraft();
  Future<Json> readProfile();
  Future<Json> saveStep(int step, int version, Json values);
  Future<Json> publish(int draftVersion, int profileVersion);
  Future<String?> readLocal();
  Future<void> writeLocal(String value);
  void close();
}

/// 冻结会话、稳定身份与端点。迟到401不退出新会话，禁止重定向/写入重放。
/// 新草稿按本人和端点分区；无法证明所有权的旧 companyDraft 不自动迁移或删除。
class CompanyEditorRepository implements CompanyEditorBackend {
  final Api api;
  final Vault vault;
  final String? _token, _identity, _scope;
  final String _endpoint;
  bool _closed = false, _invalid = false;
  final _pending = <CancelToken>{};
  CompanyEditorRepository(this.api, this.vault)
      : _token = api.token,
        _identity = api.recordingIdentity,
        _scope = privateIdentityScope(api),
        _endpoint = api.dio.options.baseUrl;
  @override
  bool get active {
    if (_closed || _invalid) return false;
    if (_token != null &&
        _token.isNotEmpty &&
        api.token == _token &&
        api.recordingIdentity == _identity &&
        _scope != null &&
        api.dio.options.baseUrl == _endpoint) {
      return true;
    }
    _invalid = true;
    return false;
  }

  void _check() {
    if (!active) throw ApiFailure('登录身份或服务地址已变化，请重新进入企业资料。');
  }

  String get _slot =>
      'companyDraft.v2.${base64Url.encode(utf8.encode(_scope!))}';
  Future<Json> _request(String method, String path, [Json? body]) async {
    _check();
    final cancel = CancelToken();
    _pending.add(cancel);
    try {
      final response = await api.dio.request<dynamic>('$_endpoint$path',
          data: body,
          cancelToken: cancel,
          options: Options(
              method: method,
              followRedirects: false,
              maxRedirects: 0,
              headers: {'Authorization': 'Bearer $_token'}));
      _check();
      if (response.statusCode != 200 ||
          response.data is! Map ||
          response.data['data'] is! Map) {
        throw const FormatException();
      }
      return Map<String, dynamic>.from(
          Repository.normalize(response.data['data']) as Map);
    } on DioException catch (failure) {
      _check();
      throw ApiFailure(
          switch (failure.response?.statusCode) {
            403 => '当前账号没有企业资料管理权限。',
            409 => '企业资料已被更新，请重新读取服务端草稿后核对。',
            422 => '资料格式不符合要求，请检查字段长度、年份和网址。',
            _ => '请求结果尚未确认，请检查网络后读取服务端核对。',
          },
          status: failure.response?.statusCode);
    } finally {
      _pending.remove(cancel);
    }
  }

  @override
  Future<Json> readDraft() => _request('GET', '/company/draft');
  @override
  Future<Json> readProfile() => _request('GET', '/company');
  @override
  Future<Json> saveStep(int step, int version, Json values) {
    if (step < 1 || step > 4) throw const FormatException();
    return _request('PUT', '/company/draft/steps/$step',
        {'version': version, 'values': values});
  }

  @override
  Future<Json> publish(int draftVersion, int profileVersion) => _request(
      'POST',
      '/company/publish',
      {'draft_version': draftVersion, 'profile_version': profileVersion});
  @override
  Future<String?> readLocal() async {
    _check();
    final value = await vault.read(_slot);
    _check();
    return value;
  }

  @override
  Future<void> writeLocal(String value) async {
    _check();
    final slot = _slot;
    await vault.write(slot, value);
    _check();
    if (await vault.read(slot) != value) throw const FormatException();
    _check();
  }

  @override
  void close() {
    _closed = true;
    for (final item in _pending) {
      item.cancel();
    }
    _pending.clear();
  }
}
