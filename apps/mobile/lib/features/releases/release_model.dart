import 'package:flutter/foundation.dart';
import 'package:dio/dio.dart';
import 'package:package_info_plus/package_info_plus.dart';
import 'package:url_launcher/url_launcher.dart';
import '../../core/api.dart';

/// 从实际安装包读取版本；不以pubspec常量或测试默认值伪造build。
/// Web/桌面不发送移动更新查询；分发渠道仅来自本次构建配置。
class InstalledRelease {
  final String platform, channel, version, packageName;
  final int build;
  const InstalledRelease(
      this.platform, this.channel, this.version, this.build, this.packageName);
  static Future<InstalledRelease> read() async {
    if (kIsWeb) throw const ReleaseUnsupported('网页版不支持应用版本检查，请使用浏览器刷新页面。');
    final platform = switch (defaultTargetPlatform) {
      TargetPlatform.android => 'android',
      TargetPlatform.iOS => 'ios',
      _ => '',
    };
    if (platform.isEmpty) throw const ReleaseUnsupported('当前平台不支持移动应用版本检查。');
    final package = await PackageInfo.fromPlatform();
    final build = int.tryParse(package.buildNumber);
    if (build == null || build < 1 || build > 2147483647) {
      throw const ReleaseUnsupported('无法识别当前安装版本，请联系内测支持。');
    }
    const configured = String.fromEnvironment('QXB_DISTRIBUTION_CHANNEL');
    final channel = configured.isEmpty
        ? (platform == 'android' ? 'direct' : 'testflight')
        : configured;
    if (!(platform == 'android'
            ? ['direct', 'play']
            : ['app_store', 'testflight'])
        .contains(channel)) {
      throw const ReleaseUnsupported('当前安装渠道配置无效，仍可继续使用应用。');
    }
    return InstalledRelease(
        platform, channel, package.version, build, package.packageName);
  }
}

class ReleaseUnsupported implements Exception {
  final String message;
  const ReleaseUnsupported(this.message);
}

/// 更新检查是匿名只读请求。单独创建无令牌Api，避免更新失败触发会话401清理；
/// 地址延迟读取，以支持登录页配置或安全存储恢复后的API地址，不发送用户身份。
class ReleaseRepository {
  final String Function() baseUrl;
  final Api Function(String) createApi;
  ReleaseRepository(this.baseUrl, {Api Function(String)? createApi})
      : createApi = createApi ?? ((url) => Api(url));
  Future<dynamic> check(InstalledRelease installed) async {
    try {
      // releases接口当前直接返回CheckResult对象；仅本适配器接受该形状，
      // 不放宽全局业务Api的data信封约束。传输不复用登录Dio/令牌/401回调。
      final response = await createApi(baseUrl())
          .dio
          .get<dynamic>('/releases/check', queryParameters: {
        'platform': installed.platform,
        'channel': installed.channel,
        'build': installed.build
      });
      if (response.data is! Map) throw ApiFailure('更新响应暂不可用');
      return response.data;
    } on DioException catch (e) {
      final body = e.response?.data;
      final id = body is Map ? body['request_id'] : null;
      // 只保留受限请求编号和HTTP状态，不向产品界面泄漏URL、响应正文或令牌。
      final requestId =
          id is String && RegExp(r'^[A-Za-z0-9._:-]{1,100}$').hasMatch(id)
              ? id
              : null;
      throw ApiFailure('暂时无法检查更新，请稍后重试',
          requestId: requestId, status: e.response?.statusCode);
    }
  }
}

/// 只接受当前平台和渠道的HTTPS页面；不下载二进制或执行远端代码。
/// direct必须与编译期批准的落地页完全一致，默认无批准地址；商店不允许
/// 跨渠道、非标准端口、用户凭据、fragment或开放重定向参数。
class ReleaseUrlPolicy {
  final String directUrl;
  const ReleaseUrlPolicy(
      {this.directUrl = const String.fromEnvironment('QXB_DIRECT_UPDATE_URL')});
  Uri? allow(String? value, InstalledRelease installed) {
    if (value == null) return null;
    final uri = Uri.tryParse(value);
    if (uri == null ||
        uri.scheme != 'https' ||
        uri.host.isEmpty ||
        uri.userInfo.isNotEmpty ||
        uri.port != 443 ||
        uri.hasFragment ||
        value.contains('\\')) {
      return null;
    }
    final path = uri.path;
    if (installed.platform == 'android' && installed.channel == 'play') {
      return uri.host == 'play.google.com' &&
              path == '/store/apps/details' &&
              uri.queryParametersAll.length == 1 &&
              uri.queryParametersAll['id']?.length == 1 &&
              uri.queryParameters['id'] == installed.packageName
          ? uri
          : null;
    }
    if (installed.platform == 'ios' && installed.channel == 'app_store') {
      return uri.host == 'apps.apple.com' &&
              !uri.hasQuery &&
              RegExp(r'^/(?:[a-zA-Z]{2}/)?app/(?:[^/]+/)?id[0-9]+$')
                  .hasMatch(path)
          ? uri
          : null;
    }
    if (installed.platform == 'ios' && installed.channel == 'testflight') {
      return uri.host == 'testflight.apple.com' &&
              !uri.hasQuery &&
              RegExp(r'^/join/[a-zA-Z0-9]{8}$').hasMatch(path)
          ? uri
          : null;
    }
    if (installed.platform == 'android' && installed.channel == 'direct') {
      // 精确匹配运维批准的页面且拒绝直接安装包地址；链接不含查询令牌。
      final lower = path.toLowerCase();
      return directUrl.isNotEmpty &&
              value == directUrl &&
              !uri.hasQuery &&
              ![
                'play.google.com',
                'apps.apple.com',
                'testflight.apple.com',
                'localhost'
              ].contains(uri.host) &&
              !RegExp(r'^[0-9.]+$').hasMatch(uri.host) &&
              uri.host.contains('.') &&
              !['.apk', '.aab', '.ipa', '.zip', '.dart', '.js']
                  .any(lower.endsWith)
          ? uri
          : null;
    }
    return null;
  }
}

class ReleaseOffer {
  final String status, version, notes;
  final int latestBuild;
  final Uri url;
  const ReleaseOffer(
      this.status, this.version, this.notes, this.latestBuild, this.url);
}

/// 失败开放：所有配置/网络/DTO错误仅作为中文状态显示，不改变业务登录或访问。
/// 启动/回前台检查共享15分钟节流（包括失败），并发查询合并；手动检查绕过节流。
/// 仅完整验证的可用链接形成optional/required提示；required在阶段二仍是提示。
class ReleaseModel extends ChangeNotifier {
  final ReleaseRepository repository;
  final Future<InstalledRelease> Function() readInstalled;
  final Future<bool> Function(Uri) openExternal;
  final DateTime Function() now;
  final ReleaseUrlPolicy policy;
  InstalledRelease? installed;
  ReleaseOffer? offer;
  String message = '查看当前安装版本与可用更新';
  bool checking = false, opening = false, dismissed = false, _closed = false;
  DateTime? _lastAttempt;
  String? _dismissedOffer;
  ReleaseModel(this.repository,
      {Future<InstalledRelease> Function()? readInstalled,
      Future<bool> Function(Uri)? openExternal,
      DateTime Function()? now,
      this.policy = const ReleaseUrlPolicy()})
      : readInstalled = readInstalled ?? InstalledRelease.read,
        openExternal = openExternal ??
            ((url) => launchUrl(url, mode: LaunchMode.externalApplication)),
        now = now ?? DateTime.now;
  bool get shouldPrompt => offer != null && !dismissed;
  void _signal() {
    if (!_closed) notifyListeners();
  }

  Future<void> check({bool force = false}) async {
    if (_closed ||
        checking ||
        (!force &&
            _lastAttempt != null &&
            now().difference(_lastAttempt!) < const Duration(minutes: 15))) {
      return;
    }
    checking = true;
    _lastAttempt = now();
    offer = null;
    _signal();
    try {
      final info = await readInstalled();
      if (_closed) return;
      installed = info;
      final data = await repository.check(info);
      if (_closed) return;
      if (data is! Map ||
          data['platform'] != info.platform ||
          data['channel'] != info.channel ||
          data['current_build'] != info.build) {
        throw const FormatException();
      }
      final status = data['status'];
      if (status == 'unconfigured') {
        if (data['latest_build'] != null ||
            data['latest_version'] != null ||
            data['minimum_build'] != null ||
            data['update_url'] != null) {
          throw const FormatException();
        }
        message = '当前渠道尚未发布更新';
      } else {
        final latest = data['latest_build'], minimum = data['minimum_build'];
        final version = data['latest_version'], notes = data['release_notes'];
        if (latest is! int ||
            latest < 1 ||
            latest > 2147483647 ||
            minimum is! int ||
            minimum < 1 ||
            minimum > latest ||
            version is! String ||
            version.trim().isEmpty ||
            version.length > 40 ||
            notes is! String ||
            notes.length > 4000) {
          throw const FormatException();
        }
        final expected = info.build < minimum
            ? 'required'
            : info.build < latest
                ? 'optional'
                : 'current';
        if (status != expected) throw const FormatException();
        if (status == 'current') {
          message = '当前已是最新版本';
        } else {
          final rawUrl = data['update_url'];
          final url = policy.allow(rawUrl is String ? rawUrl : null, info);
          if (url == null) throw const FormatException();
          offer = ReleaseOffer(status as String, version, notes, latest, url);
          dismissed = !force &&
              _dismissedOffer == '${info.platform}/${info.channel}/$latest';
          message = status == 'required' ? '建议尽快更新；当前仍可继续使用' : '有新版本可用';
        }
      }
    } on ReleaseUnsupported catch (e) {
      if (!_closed) message = e.message;
    } on FormatException {
      if (!_closed) message = '更新配置暂不可用，仍可继续使用应用';
    } on ApiFailure catch (e) {
      if (!_closed) {
        final id = e.requestId;
        final reference =
            id != null && RegExp(r'^[A-Za-z0-9._:-]{1,100}$').hasMatch(id)
                ? '\n请求编号：$id'
                : '';
        message =
            '${e.status == 503 ? '更新服务暂不可用，请稍后重试' : '暂时无法检查更新，请稍后重试'}$reference';
      }
    } catch (_) {
      if (!_closed) message = '暂时无法检查更新，请稍后重试';
    } finally {
      if (!_closed) {
        checking = false;
        _signal();
      }
    }
  }

  void dismiss() {
    if (offer?.status != 'optional' || installed == null) return;
    _dismissedOffer =
        '${installed!.platform}/${installed!.channel}/${offer!.latestBuild}';
    dismissed = true;
    _signal();
  }

  Future<void> open() async {
    if (opening || offer == null || installed == null || _closed) return;
    // 点击时再次校验，链接永不附加身份或自动进行安装。
    final url = policy.allow(offer!.url.toString(), installed!);
    if (url == null) return;
    opening = true;
    _signal();
    try {
      if (!await openExternal(url) && !_closed) message = '无法打开更新页面，请稍后重试';
    } catch (_) {
      if (!_closed) message = '无法打开更新页面，请稍后重试';
    } finally {
      if (!_closed) {
        opening = false;
        _signal();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    super.dispose();
  }
}
