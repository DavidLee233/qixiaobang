part of 'api.dart';

/// 每次显式登录创建新编号，刷新保留编号。只有启动恢复可以通过后端
/// 刷新建立身份；已打开的标签绝不能因收到存储事件而登录另一个账号。
class WebSession extends Session {
  WebSession(Uri page, Vault vault, this._tabs,
      {Api Function(String)? createApi})
      : _base = webApiBase(page),
        _createApi = createApi ?? Api.new,
        super((createApi ?? Api.new)(webApiBase(page)), vault) {
    _protect(api);
    _stop = _tabs.listen(() {
      if (_login != null) unawaited(synchronize());
    });
  }

  final String _base;
  final Api Function(String) _createApi;
  final WebCoordination _tabs;
  late final VoidCallback _stop;
  String? _login;
  bool _starting = false;
  bool _closed = false;

  @override
  void dispose() {
    _closed = true;
    unawaited(NativeMeetingAudio.clearAll());
    _stop();
    api.dio.close(force: true);
    super.dispose();
  }

  /// 缺少 Web Locks、禁用安全存储、写入超额等情况均停止使用凭据。
  /// 不展示底层异常（可能含密文或请求参数），也不降级到无锁或明文。
  Future<void> _locked(Future<void> Function() action) async {
    if (_closed || storageUnavailable || _base.isEmpty) {
      throw ApiFailure('当前页面无法安全登录');
    }
    try {
      await _tabs.exclusive(action);
    } on ApiFailure {
      rethrow;
    } catch (_) {
      storageUnavailable = true;
      _detach('无法安全读写会话，请检查浏览器设置后刷新页面。');
      throw ApiFailure('浏览器安全存储或跨标签锁不可用');
    }
  }

  void _detach(String? notice) {
    if (_closed) return;
    logoutNotice = notice;
    if (_login != null) {
      // 先断开所有旧仓储持有的 Api。即使迟到的回调继续发起下一步，
      // 也拿不到随后在本页登录的新账号令牌。
      _login = null;
      identity = null;
      api.token = api.recordingIdentity = null;
      unawaited(NativeMeetingAudio.clearAll());
      api.dio.close(force: true);
      _api = _createApi(_base);
      _bindUser();
      _protect(api);
    }
    notifyListeners();
  }

  // 一次写入绑定来源、登录编号及完整签发回执。旧格式没有可靠的来源
  // 绑定，不能将其 refresh_token 转发给当前站点。
  Future<({String login, Json data})?> _read() async {
    final raw = await vault.read('session');
    if (raw == null) return null;
    try {
      if (jsonDecode(raw)
          case {'base': String base, 'login': String login, 'data': Json data}
          when base == _base && login.isNotEmpty && _validSession(data)) {
        return (login: login, data: data);
      }
    } on FormatException {
      // 仅在锁内删除当前读取的损坏记录，不碰安装标识及其他分区。
    }
    await vault.clear();
    return null;
  }

  Future<void> _store(String login, Json data) async {
    // 标签内只存随机编号，即使整页刷新也能拒绝另一登录。写入失败时
    // 不发布共享凭据，编号本身不能用于 API 请求或恢复身份。
    _tabs.rememberLogin(login);
    await vault.write(
        'session',
        jsonEncode({
          'base': _base,
          'login': login,
          'data': data,
        }));
    if (_closed) return;
    _login = login;
    _bind(data);
  }

  @override
  Future<void> restore() async {
    if (_starting || ready) return;
    _starting = true;
    try {
      if (_base.isEmpty) return;
      await _locked(() async {
        await _installation();
        final old = await _read();
        if (old == null) return;
        final previous = _tabs.previousLogin;
        if (previous != null && previous != old.login) {
          logoutNotice = '其他页面已切换登录，请重新登录。';
          return;
        }
        try {
          final result = await api.call('POST', '/auth/refresh',
              body: {'refresh_token': old.data['refresh_token']});
          if (!_validSession(result) || !_sameOwner(old.data, result)) {
            await vault.clear();
            throw ApiFailure('刷新身份不一致，请重新登录');
          }
          await _store(old.login, result);
        } on ApiFailure catch (error) {
          // 仅明确失效才删除。断网或 5xx 时本页不进入工作区，
          // 其他标签页仍可继续使用原记录，用户也可刷新页面再试。
          if (error.status == 401) await vault.clear();
          rethrow;
        }
      });
    } on ApiFailure {
      if (!storageUnavailable) logoutNotice = '未能恢复会话，请刷新页面或重新登录。';
    } finally {
      ready = true;
      if (!_closed) notifyListeners();
    }
  }

  @override
  Future<void> signIn(String path, Json body) async {
    final client = api;
    await _locked(() async {
      if (!ready || _login != null || client != api || _closed) {
        throw ApiFailure('登录状态已变化，请重新打开登录页');
      }
      final device = await _installation();
      final result =
          await client.call('POST', path, body: {...body, ...device});
      if (!_validSession(result)) throw ApiFailure('登录接口缺少有效身份或令牌');
      final random = Random.secure();
      final login =
          base64UrlEncode(List.generate(24, (_) => random.nextInt(256)));
      await _store(login, result);
      if (!_closed) notifyListeners();
    });
  }

  /// 前后台切换、存储事件和私有请求共用。事件可能延迟、合并或乱序，
  /// 一律在锁内取当前记录。旧 401 无权删除新令牌，也不自动重放写入。
  Future<void> synchronize({String? rejected}) async {
    final login = _login;
    if (login == null) return;
    try {
      await _locked(() async {
        final current = await _read();
        if (_closed || login != _login) return;
        if (current == null ||
            current.login != login ||
            !_sameOwner(identity!, current.data) ||
            identity!['role'] != current.data['role']) {
          _detach('其他页面已退出或切换身份，请重新登录。');
        } else if (rejected != null &&
            current.data['access_token'] == rejected) {
          await vault.clear();
          _detach('登录已失效，请重新登录。');
        } else if (api.token != current.data['access_token']) {
          // 音频仓储冻结进入时的凭据。旧页面即使仍在等授权，也不得继续开麦。
          unawaited(NativeMeetingAudio.clearAll());
          _bind(current.data);
          notifyListeners();
        }
      });
    } on ApiFailure {
      // 锁或存储不可用时 _locked 已阻断私有访问。
    }
  }

  @override
  Future<void> clear() => _end();

  @override
  Future<void> logout({bool all = false}) => _end(all: all);

  Future<void> _end({bool? all}) async {
    final login = _login, owner = identity;
    if (login == null || owner == null) return;
    _detach(null);
    await _locked(() async {
      final current = await _read();
      if (current == null ||
          current.login != login ||
          !_sameOwner(owner, current.data)) {
        return;
      }
      try {
        await vault.clear();
      } catch (_) {
        // 删除失败仍尝试撤销已确认归属的服务端会话。不得报告本机已清理。
        if (all != null) {
          try {
            await _revoke(current.data, all);
          } catch (_) {
            // 本地与远端均无法确认时，统一由 _locked 阻止再次使用凭据。
          }
        }
        rethrow;
      }
      if (all == null) return;
      try {
        await _revoke(current.data, all);
      } catch (_) {
        logoutNotice = all
            ? '本机已退出，其他设备是否退出尚未确认。请重新登录检查设备列表。'
            : '本机已退出，服务端尚未确认。请在已登录设备中核对设备列表。';
        if (!_closed) notifyListeners();
        throw ApiFailure(logoutNotice!);
      }
    });
  }

  // 使用锁内读取的最新同次登录令牌，独立短连接不再进入业务请求锁。
  Future<void> _revoke(Json data, bool all) async {
    final remote = _createApi(_base)..token = data['access_token'];
    try {
      await remote.call('POST', all ? '/auth/logout' : '/auth/logout-current');
    } finally {
      remote.dio.close(force: true);
    }
  }

  /// 覆盖直接用 Dio 的上传、下载及流式接口。请求前和返回私有数据前
  /// 都核对原令牌；已创建的请求不得改用另一个令牌继续发送。
  void _protect(Api client) {
    client._webSession = this;
    client.dio.httpClientAdapter =
        chatStreamAdapter(client.dio.httpClientAdapter);
    client.onUnauthorized = null;
    bool allowed(RequestOptions options) {
      try {
        final uri = options.uri;
        return _base.isNotEmpty &&
            options.baseUrl == _base &&
            uri.userInfo.isEmpty &&
            uri.origin == Uri.parse(_base).origin &&
            uri.path.startsWith('/api/v1/') &&
            !uri.hasFragment;
      } catch (_) {
        return false;
      }
    }

    Future<bool> active(RequestOptions options, {bool denied = false}) async {
      if (_closed || client != api || storageUnavailable) return false;
      final auth = options.headers['Authorization'];
      if (auth == null) return true;
      final token = client.token;
      if (token == null || auth != 'Bearer $token') return false;
      await synchronize(rejected: denied ? token : null);
      return !_closed && client == api && client.token == token;
    }

    DioException stopped(RequestOptions request) => DioException(
        requestOptions: request,
        type: DioExceptionType.cancel,
        message: '服务地址或登录状态已变化，请刷新页面');

    client.dio.interceptors.add(InterceptorsWrapper(
      onRequest: (options, handler) async {
        if (!allowed(options) || !await active(options)) {
          handler.reject(stopped(options));
          return;
        }
        handler.next(options);
      },
      onResponse: (response, handler) async {
        if (!await active(response.requestOptions,
            denied: response.statusCode == 401)) {
          handler.reject(stopped(response.requestOptions));
          return;
        }
        handler.next(response);
      },
      onError: (error, handler) async {
        if (error.response?.statusCode == 401) {
          await active(error.requestOptions, denied: true);
        }
        handler.next(error);
      },
    ));
  }
}
