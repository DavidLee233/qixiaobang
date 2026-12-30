import 'dart:convert';
import 'dart:math';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'native_notifications.dart';
import 'meeting_audio.dart';

typedef Json = Map<String, dynamic>;

/// 所有私有请求只接受服务端身份。客户端不传 tenant_id 或 owner_id。
/// 不自动重放写操作；调用方明确提交，避免弱网时重复扣额度或创建资源。
class ApiFailure implements Exception {
  final String message;
  final String? requestId;
  final int? status;
  final String? code;
  ApiFailure(this.message, {this.requestId, this.status, this.code});
  @override
  String toString() =>
      '$message${requestId == null ? '' : '\n请求编号：$requestId'}';
}

abstract interface class Vault {
  Future<String?> read(String key);
  Future<void> write(String key, String value);
  Future<void> clear();
}

class SecureVault implements Vault {
  final FlutterSecureStorage storage = const FlutterSecureStorage();
  @override
  Future<String?> read(String key) => storage.read(key: 'qxb.$key');
  @override
  Future<void> write(String key, String value) =>
      storage.write(key: 'qxb.$key', value: value);
  @override
  Future<void> clear() async {
    // 仅清理会话命名空间，独立的原身份恢复定位不能随退出丢失。
    // 先复制键集合，兼容返回共享映射的存储实现，避免删除时改变迭代集合。
    final values = await storage.readAll();
    for (final key in values.keys.where((k) => k.startsWith('qxb.')).toList()) {
      if (key == 'qxb.installation') continue;
      await storage.delete(key: key);
    }
  }
}

class Api {
  final Dio dio;
  String? token;

  /// 仅来自成功签发的身份，用于本机草稿分区；不作为服务端鉴权参数。
  /// 不含令牌或密码，退出时解除绑定；录音仓储另冻结会话以拒绝迟到操作。
  String? recordingIdentity;
  // 只在读取时取登录回执中的 user_id，不另存成员编号，也不从令牌推算。
  // 短编号的测试账号没有录音分区，仍可使用行动中心的本人标识。
  String? Function()? _sessionUser;
  String? get currentUserId {
    if (token == null || token!.isEmpty) return null;
    final current = _sessionUser;
    if (current != null) return current();
    // 未装配 Session 的独立工作区仅信任已有的企业、本人身份二元组。
    final scope = recordingIdentity;
    if (scope == null) return null;
    try {
      if (jsonDecode(scope) case [String _, String user] when user.isNotEmpty) {
        return user;
      }
    } on FormatException {
      return null;
    }
    return null;
  }

  Future<void> Function()? onUnauthorized;
  Api(String baseUrl, {Dio? transport})
      : dio = transport ??
            Dio(
              BaseOptions(
                baseUrl: baseUrl,
                connectTimeout: const Duration(seconds: 15),
                receiveTimeout: const Duration(seconds: 30),
                sendTimeout: const Duration(seconds: 60),
              ),
            );

  Future<dynamic> call(
    String method,
    String path, {
    dynamic body,
    Json? query,
    String? idempotencyKey,
    ProgressCallback? progress,
  }) async {
    if (dio.options.baseUrl.isEmpty) throw ApiFailure('请先配置测试 API 地址');
    final sentToken = token;
    try {
      final response = await dio.request<dynamic>(
        path,
        data: body,
        queryParameters: query == null
            ? null
            : {
                for (final e in query.entries)
                  if (e.value != null && e.value != '') e.key: e.value
              },
        onSendProgress: progress,
        options: Options(
          method: method,
          headers: {
            if (token != null) 'Authorization': 'Bearer $token',
            if (idempotencyKey != null) 'Idempotency-Key': idempotencyKey,
          },
        ),
      );
      if (response.data is! Map ||
          !(response.data as Map).containsKey('data')) {
        throw ApiFailure('接口响应格式不符合契约');
      }
      return response.data['data'];
    } on DioException catch (e) {
      final data = e.response?.data;
      if (e.response?.statusCode == 401 &&
          sentToken != null &&
          token == sentToken) {
        await onUnauthorized?.call();
      }
      final error = data is Map ? data['error'] ?? data['detail'] : null;
      final code = error is Map ? error['code'] : null;
      // 旧版服务也会返回稳定错误码，应避免通用提示掩盖可处理的业务失败。
      final businessMessage = switch (code) {
        'INSUFFICIENT_POINTS' => '帮豆余额不足，本次操作未扣除帮豆。',
        _ => null,
      };
      throw ApiFailure(
        businessMessage ??
            (error is Map
                ? '${error['message'] ?? error['code']}'
                : (e.response?.statusCode == 401
                    ? '登录已失效，请重新登录'
                    : '请求失败，请检查网络后重试')),
        status: e.response?.statusCode,
        code: code is String ? code : null,
        requestId: data is Map ? data['request_id']?.toString() : null,
      );
    }
  }
}

/// 单个会话记录原子写入安全存储。恢复必须先向服务端刷新令牌，
/// 不以本地存在令牌冒充已登录。退出清理会话与页面缓存，私有录音草稿
/// 解除设备绑定后保留在原身份分区，只有该账号重新登录并主动恢复才可读。
class Session extends ChangeNotifier {
  final Api api;
  final Vault vault;
  Json? identity;
  bool ready = false;
  bool storageUnavailable = false;
  String? logoutNotice;
  Session(this.api, this.vault) {
    api.onUnauthorized = clear;
    api._sessionUser = () {
      final id = identity?['user_id'];
      return id is String && id.isNotEmpty ? id : null;
    };
  }
  Future<void> restore() async {
    storageUnavailable = false;
    try {
      final endpoint = await vault.read('endpoint');
      if (endpoint != null && api.dio.options.baseUrl.isEmpty) {
        api.dio.options.baseUrl = endpoint;
      }
      final raw = await vault.read('session');
      if (raw != null) {
        final old = jsonDecode(raw) as Json;
        await _accept(
          await api.call(
            'POST',
            '/auth/refresh',
            body: {'refresh_token': old['refresh_token']},
          ),
        );
      }
    } catch (_) {
      api.token = null;
      api.recordingIdentity = null;
      identity = null;
      // 桌面密钥环锁定时读、删均可能失败。仍结束启动，拒绝进入私有页，
      // 不把令牌改存明文，也不将清理失败当作已清除。
      try {
        await vault.clear();
      } catch (_) {
        storageUnavailable = true;
      }
    }
    ready = true;
    notifyListeners();
  }

  Future<void> login(String username, String password) =>
      signIn('/auth/login', {'username': username, 'password': password});

  /// 安装标识不含硬件序列号，绑定到安全存储而不是用户资料；清空应用数据视作新设备。
  Future<Json> _installation() async {
    var id = await vault.read('installation');
    if (id == null || !RegExp(r'^[a-f0-9]{64}$').hasMatch(id)) {
      final random = Random.secure();
      id = List.generate(
              32, (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0'))
          .join();
      await vault.write('installation', id);
    }
    final name = kIsWeb
        ? '网页浏览器'
        : switch (defaultTargetPlatform) {
            TargetPlatform.android => 'Android',
            TargetPlatform.iOS => 'iOS',
            TargetPlatform.macOS => 'macOS',
            TargetPlatform.windows => 'Windows',
            TargetPlatform.linux => 'Linux',
            _ => '企小帮客户端'
          };
    return {'device_id': id, 'device_name': name};
  }

  Future<void> signIn(String path, Json body) async {
    final device = await _installation();
    await vault.write('endpoint', api.dio.options.baseUrl);
    await _accept(await api.call('POST', path, body: {...body, ...device}));
    notifyListeners();
  }

  Future<void> _accept(dynamic result) async {
    final value = Map<String, dynamic>.from(result as Map);
    if (value['access_token'] == null || value['refresh_token'] == null) {
      throw ApiFailure('登录接口缺少会话令牌');
    }
    await vault.write('session', jsonEncode(value));
    logoutNotice = null;
    identity = value;
    api.token = value['access_token'] as String;
    final uuid =
        RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$');
    final user = value['user_id'], tenant = value['tenant_id'];
    api.recordingIdentity = user is String &&
            tenant is String &&
            uuid.hasMatch(user) &&
            uuid.hasMatch(tenant)
        ? jsonEncode([tenant.toLowerCase(), user.toLowerCase()])
        : null;
  }

  Future<void> logout({bool all = false}) async {
    logoutNotice = null;
    try {
      await api.call('POST', all ? '/auth/logout' : '/auth/logout-current');
    } catch (_) {
      // clear 会立即卸载私有页，将未确认状态交给登录页保留，不能让用户误以为远端已退出。
      logoutNotice = all
          ? '本机已退出，其他设备是否退出尚未确认。请重新登录，在「账号与安全」中检查。'
          : '本机已退出，服务端尚未确认。请在已登录设备中核对设备列表。';
    } finally {
      await clear();
    }
    if (logoutNotice != null) throw ApiFailure(logoutNotice!);
  }

  Future<void> clear() async {
    api.token = null;
    api.recordingIdentity = null;
    identity = null;
    // 立即卸载含私有资料的路由，不等待原生通道或安全存储响应。
    notifyListeners();
    await NativeMeetingAudio.clearAll();
    await vault.clear();
    await NativeNotifications().clear();
    notifyListeners();
  }
}
