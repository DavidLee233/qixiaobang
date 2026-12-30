// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/app_theme.dart';

enum _Vendor {
  smtp('邮箱', 'SMTP 账号', 'SMTP 密码或授权码'),
  tencent('腾讯云短信', '腾讯云 SecretId', '腾讯云 SecretKey'),
  aliyun('阿里云短信', '阿里云 AccessKey ID', '阿里云 AccessKey Secret');

  const _Vendor(this.label, this.idLabel, this.secretLabel);
  final String label, idLabel, secretLabel;
  String get channel => this == smtp ? 'email' : 'phone';
}

// 只保留公开字段。配置按媒介索引，两个短信厂商共享同一条记录和版本。
typedef _Channel = ({
  _Vendor vendor,
  int version,
  String signature,
  String template,
  String appId,
  int limit,
  bool enabled,
  bool hasKey,
});

typedef _Deployment = ({
  Map<String, _Channel> channels,
  bool live,
  bool signup,
  bool keyReady,
  bool smtpReady,
});

_Channel _parseChannel(Map row) {
  final vendor = _Vendor.values.byName(row['vendor'] as String);
  final version = row['version'] as int;
  final limit = row['daily_limit'] as int;
  if (row['channel'] != vendor.channel ||
      version < 1 ||
      limit < 1 ||
      limit > 10000) {
    throw const FormatException();
  }
  return (
    vendor: vendor,
    version: version,
    signature: row['signature'] as String,
    template: row['template'] as String,
    appId: row['app_id'] as String,
    limit: limit,
    enabled: row['enabled'] as bool,
    hasKey: row['has_key'] as bool,
  );
}

/// 列表本身逐请求检查平台运营权限。只接受原会话的成功回执，不能由企业角色推断权限。
class _ChannelRepository {
  _ChannelRepository(this.session)
      : _token = session.api.token,
        _identity = session.identity,
        _endpoint = session.api.dio.options.baseUrl;

  static const _path = '/admin/auth-channels';
  final Session session;
  final String? _token;
  final Json? _identity;
  final String _endpoint;

  bool get active =>
      _token?.isNotEmpty == true &&
      _token == session.api.token &&
      identical(_identity, session.identity) &&
      _endpoint == session.api.dio.options.baseUrl;

  Future<_Deployment> read() async {
    final data = await session.api.call('GET', _path) as Map;
    final channels = <String, _Channel>{};
    for (final row in data['items'] as List) {
      final item = _parseChannel(row as Map);
      if (channels.containsKey(item.vendor.channel)) {
        throw const FormatException();
      }
      channels[item.vendor.channel] = item;
    }
    return (
      channels: channels,
      live: data['live'] as bool,
      signup: data['signup'] as bool,
      keyReady: data['key_ready'] as bool,
      smtpReady: data['smtp_ready'] as bool,
    );
  }

  /// PUT 只提交所见版本。密码和凭据只在本次请求中使用，连异常持有的请求体也要清理。
  Future<_Channel> save(_Channel next, Json body) async {
    try {
      final saved = _parseChannel(
          await session.api.call('PUT', _path, body: body) as Map);
      if (saved != next) throw const FormatException();
      return saved;
    } finally {
      body.remove('password');
      body.remove('key_id');
      body.remove('secret');
    }
  }
}

bool _validEmail(String value) {
  final parts = value.split('@');
  if (parts.length != 2 || !parts.last.contains('.')) return false;
  final local = parts.first;
  final domainPart = RegExp(r'^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$');
  return RegExp(r'^[a-zA-Z0-9_+.-]{1,64}$').hasMatch(local) &&
      !local.startsWith('.') &&
      !local.endsWith('.') &&
      !local.contains('..') &&
      parts.last.split('.').every(domainPart.hasMatch);
}

// 部署开关只随 GET 返回，保存回执的版本仅对应渠道配置。
String _deliveryPreview(bool live) => '上次读取时，真实投递开关${live ? "开启" : "关闭"}';

// 不展示异常正文、请求编号或原始响应，避免把请求中的凭据带回界面。
String _failure(Object error, {required bool writing}) {
  final status = error is ApiFailure ? error.status : null;
  return switch (status) {
    401 => '登录已失效，请重新登录。',
    403 when writing => '未通过复核，请核对当前平台账号密码和运营权限。',
    403 => '仅平台运营管理员可管理验证码投递渠道。',
    409 => '配置已更新，请刷新核对后重新编辑。',
    422 => '配置未通过校验，请核对渠道参数、凭据和启用状态。',
    429 => '操作过于频繁，请稍后再试。',
    503 => '验证服务或凭据未就绪，请核对部署配置并重新填写凭据。',
    _ when writing => '保存结果未确认，请刷新核对当前版本，避免重复提交。',
    _ => '无法读取渠道配置，请检查网络或服务状态后重试。',
  };
}

class ChannelPage extends StatefulWidget {
  const ChannelPage({super.key, required this.session});
  final Session session;

  @override
  State<ChannelPage> createState() => _ChannelPageState();
}

class _ChannelPageState extends State<ChannelPage> {
  late final _ChannelRepository _repository;
  final _signature = TextEditingController();
  final _template = TextEditingController();
  final _appId = TextEditingController();
  final _limit = TextEditingController();
  final _keyId = TextEditingController();
  final _secret = TextEditingController();
  final _password = TextEditingController();
  final _scroll = ScrollController();
  Key _credentialKey = UniqueKey();

  _Deployment? _data;
  _Vendor _vendor = _Vendor.smtp;
  bool _enabled = false, _clear = false, _busy = false, _expired = false;
  String? _error, _notice;

  _Channel? get _saved => _data?.channels[_vendor.channel];
  bool get _switching => _saved != null && _saved!.vendor != _vendor;
  bool get _hasKey => _saved?.hasKey == true;
  bool get _email => _vendor == _Vendor.smtp;
  bool get _tencent => _vendor == _Vendor.tencent;
  bool get _current =>
      !_expired &&
      identical(widget.session, _repository.session) &&
      _repository.active;

  @override
  void initState() {
    super.initState();
    _repository = _ChannelRepository(widget.session);
    widget.session.addListener(_checkSession);
    _load();
  }

  @override
  void didUpdateWidget(ChannelPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    _checkSession();
  }

  // 即使页面仍在返回栈内，旧身份的表单和迟到响应也不能交给下一位运营人员。
  bool _checkSession() {
    if (!mounted || _expired) return false;
    if (_current) return true;
    setState(() {
      _expired = true;
      _data = null;
      _reset();
      _busy = false;
      _error = '身份或服务器已变化，请重新进入页面。';
    });
    return false;
  }

  void _forgetSecrets() {
    // 重建凭据编辑器，连同 Flutter 为文本框维护的撤销历史一起丢弃。
    // 仅清空 controller 仍可能让桌面用户撤销清空，误把前一厂商的凭据提交给新厂商。
    _credentialKey = UniqueKey();
    _keyId.clear();
    _secret.clear();
    _password.clear();
  }

  void _reset() {
    _forgetSecrets();
    final row = _switching ? null : _saved;
    _signature.text = row?.signature ?? '';
    _template.text = _email ? '' : row?.template ?? '';
    _appId.text = _tencent ? row?.appId ?? '' : '';
    _limit.text = _saved?.limit.toString() ?? '';
    _enabled = row?.enabled ?? false;
    _clear = false;
    _error = _notice = null;
  }

  @override
  void dispose() {
    _repository.session.removeListener(_checkSession);
    _forgetSecrets();
    for (final field in [
      _signature,
      _template,
      _appId,
      _limit,
      _keyId,
      _secret,
      _password
    ]) {
      field.dispose();
    }
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    if (!_checkSession() || _busy) return;
    setState(() {
      _busy = true;
      _data = null;
      _reset();
    });
    try {
      final data = await _repository.read();
      if (!_checkSession()) return;
      _data = data;
      _vendor = data.channels[_vendor.channel]?.vendor ?? _vendor;
      _reset();
    } catch (e) {
      if (_checkSession()) _error = _failure(e, writing: false);
    } finally {
      if (_checkSession()) setState(() => _busy = false);
    }
  }

  bool get _dirty {
    final row = _switching ? null : _saved;
    return _clear ||
        _keyId.text.isNotEmpty ||
        _secret.text.isNotEmpty ||
        _signature.text != (row?.signature ?? '') ||
        _template.text != (_email ? '' : row?.template ?? '') ||
        _appId.text != (_tencent ? row?.appId ?? '' : '') ||
        _limit.text != (_saved?.limit.toString() ?? '') ||
        _enabled != (row?.enabled ?? false);
  }

  Future<void> _change([_Vendor? vendor]) async {
    if (!_checkSession() || _busy || vendor == _vendor) return;
    FocusScope.of(context).unfocus();
    if (_dirty) {
      final discard = await _confirm('放弃未保存的修改？', '继续会清空本页输入，包括尚未保存的凭据。');
      if (!discard || !_checkSession()) return;
    }
    if (vendor == null) return _load();
    setState(() {
      _vendor = vendor;
      _reset();
    });
  }

  String? _validate() {
    final signature = _signature.text.trim();
    if (signature.isEmpty ||
        signature.runes.length > 100 ||
        RegExp(r'[\x00-\x1f\x7f]').hasMatch(_signature.text)) {
      return _email ? '请填写 100 个字符以内的发件邮箱。' : '请填写 100 个字符以内的短信签名。';
    }
    if (_email) {
      if (!_validEmail(signature)) return '请填写正确的发件邮箱。';
      if (!_data!.smtpReady) {
        if (_enabled) return '邮件服务器未就绪，请先停用邮箱渠道。';
        if (_keyId.text.isNotEmpty || _secret.text.isNotEmpty) {
          return '邮件服务器未部署，暂不能写入邮箱凭据。';
        }
      }
    } else if (_tencent) {
      if (!RegExp(r'^[0-9]{1,100}$').hasMatch(_template.text.trim())) {
        return '腾讯云模板 ID 必须为 1 至 100 位数字。';
      }
      if (!RegExp(r'^[0-9]{1,32}$').hasMatch(_appId.text.trim())) {
        return '腾讯云应用 ID 必须为 1 至 32 位数字。';
      }
    } else if (!RegExp(r'^[A-Za-z0-9_]{1,100}$')
        .hasMatch(_template.text.trim())) {
      return '阿里云模板代码限 1 至 100 位字母、数字或下划线。';
    }
    final limit = int.tryParse(_limit.text.trim(), radix: 10);
    if (limit == null || limit < 1 || limit > 10000) {
      return '24 小时上限须为 1 至 10000 的整数。';
    }
    final id = _keyId.text, secret = _secret.text;
    if (_clear && (_enabled || id.isNotEmpty || secret.isNotEmpty)) {
      return '清除旧凭据前请停用渠道并留空两项凭据。';
    }
    if (id.isEmpty != secret.isEmpty) return '请成对填写账号或密钥 ID 与对应的密码或密钥。';
    if (!RegExp(r'^[!-~]{0,256}$').hasMatch(id) ||
        !RegExp(r'^[ -~]{0,512}$').hasMatch(secret)) {
      return '凭据仅支持可打印的半角字符，账号或 ID 最多 256 位且不含空格，密码或密钥最多 512 位。';
    }
    if ((_enabled || id.isNotEmpty) && !_data!.keyReady) {
      return '密钥服务未就绪，暂时只能停用渠道并留空凭据。';
    }
    if (_switching && _hasKey && !_clear && id.isEmpty) {
      return '切换短信厂商时，请填写新凭据或明确清除旧凭据。';
    }
    if (_enabled && !_hasKey && id.isEmpty) return '启用渠道前请填写两项凭据。';
    return null;
  }

  Future<bool> _confirm(String title, String details,
      {bool save = false}) async {
    setState(() => _busy = true);
    String? invalid;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialog) => ListenableBuilder(
        listenable: _repository.session,
        builder: (_, child) => StatefulBuilder(builder: (context, update) {
          void accept() {
            if (save && !_current) return Navigator.pop(dialog, false);
            final length = _password.text.runes.length;
            if (save && (length < 10 || length > 256)) {
              update(() => invalid = '请输入 10 至 256 位的当前平台账号密码。');
              return;
            }
            Navigator.pop(dialog, true);
          }

          return AlertDialog(
            scrollable: true,
            title: Text(title),
            content: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(_current ? details : '身份已变化，请重新进入页面。'),
                if (save && _current) ...[
                  const SizedBox(height: 20),
                  _input(_password, '当前平台账号密码', private: true, error: invalid),
                ],
              ],
            ),
            actions: [
              TextButton(
                  onPressed: () => Navigator.pop(dialog, false),
                  child: const Text('取消')),
              if (_current)
                FilledButton(
                    onPressed: accept, child: Text(save ? '确认保存' : '放弃修改')),
            ],
          );
        }),
      ),
    );
    if (!_checkSession()) return false;
    setState(() => _busy = false);
    if (confirmed != true) _password.clear();
    return confirmed == true;
  }

  Future<void> _save() async {
    if (!_checkSession() || _busy || _data == null) return;
    FocusScope.of(context).unfocus();
    setState(() {
      _notice = null;
      _error = _validate();
    });
    if (_error != null) return;

    final version = _saved?.version ?? 0;
    final replace = _keyId.text.isNotEmpty;
    final next = (
      vendor: _vendor,
      version: version + 1,
      signature: _signature.text.trim(),
      template: _email ? '' : _template.text.trim(),
      appId: _tencent ? _appId.text.trim() : '',
      limit: int.parse(_limit.text.trim(), radix: 10),
      enabled: _enabled,
      hasKey: !_clear && (_hasKey || replace),
    );
    final summary = [
      '${_vendor.label} · 版本 $version\n${_enabled ? "启用" : "停用"} · 24 小时上限 ${next.limit} 次',
      if (_switching) '将替换全平台的${_saved!.vendor.label}配置。',
      if (_clear)
        '将永久清除${_saved!.vendor.label}的旧凭据。'
      else if (replace)
        _hasKey ? '将替换已存凭据。' : '将写入新凭据。'
      else if (_hasKey)
        '保留已存凭据。',
      if (_enabled) '${_deliveryPreview(_data!.live)}。若发送时开关开启，实际投递可能产生费用。',
    ].join('\n');
    if (!await _confirm('复核渠道配置', summary, save: true) || !_checkSession()) {
      return;
    }

    final body = <String, dynamic>{
      'vendor': next.vendor.name,
      'version': version,
      'signature': next.signature,
      'template': next.template,
      'app_id': next.appId,
      'daily_limit': next.limit,
      'enabled': next.enabled,
      'clear': _clear,
      if (replace) 'key_id': _keyId.text,
      if (replace) 'secret': _secret.text,
      'password': _password.text,
    };
    _forgetSecrets();
    setState(() => _busy = true);
    try {
      final saved = await _repository.save(next, body);
      if (!_checkSession()) return;
      _data!.channels[_vendor.channel] = saved;
      _reset();
      _notice = '${_vendor.label}配置已保存 · 版本 ${saved.version}';
      if (_scroll.hasClients) _scroll.jumpTo(0);
    } catch (e) {
      if (!_checkSession()) return;
      // 读取后部署可能变化。撤下过期表单，避免引导运营人员反复输入无处绑定的凭据。
      if (_email &&
          e is ApiFailure &&
          e.status == 422 &&
          e.message == '未部署邮件服务器') {
        _data = null;
        _reset();
        _error = '邮件服务器未部署，无法启用或写入邮箱凭据。请刷新配置。';
        return;
      }
      // 权限丢失、版本冲突、回执不符或断网时，撤下旧表单，防止盲目重交。
      final correctable = e is ApiFailure &&
          (e.status == 422 ||
              e.status == 429 ||
              (e.status == 403 && e.message == '账号或密码错误'));
      if (!correctable) {
        _data = null;
        _reset();
      }
      _error = _failure(e, writing: true);
      if (correctable && replace) _error = '$_error 请重新填写两项凭据。';
    } finally {
      if (_checkSession()) setState(() => _busy = false);
    }
  }

  void _edit([VoidCallback? change]) {
    if (_busy || !_checkSession()) return;
    if (change == null && _notice == null && _error == null) return;
    setState(() {
      change?.call();
      _notice = _error = null;
    });
  }

  Widget _input(
    TextEditingController field,
    String label, {
    TextInputType? keyboard,
    String? hint,
    bool private = false,
    String? error,
  }) {
    final password = field == _password;
    return TextField(
      key: ObjectKey(field),
      controller: field,
      enabled: password || !_busy,
      obscureText: private,
      autocorrect: false,
      enableSuggestions: false,
      enableIMEPersonalizedLearning: false,
      autofillHints: null,
      smartDashesType: SmartDashesType.disabled,
      smartQuotesType: SmartQuotesType.disabled,
      keyboardType: private ? TextInputType.visiblePassword : keyboard,
      textInputAction: password || field == _secret
          ? TextInputAction.done
          : TextInputAction.next,
      onChanged: password ? null : (_) => _edit(),
      decoration: InputDecoration(
        labelText: label,
        hintText: hint,
        errorText: error,
        errorMaxLines: 3,
        suffixIcon: private ? const Icon(Icons.lock_outline, size: 18) : null,
      ),
    );
  }

  Widget _message(String text, {bool error = false}) {
    final color = error ? PhoneColors.danger : PhoneColors.green;
    return Semantics(
      liveRegion: true,
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(error ? Icons.error_outline : Icons.check_circle_outline,
            size: 20, color: color),
        const SizedBox(width: 8),
        Expanded(child: Text(text, style: TextStyle(color: color))),
      ]),
    );
  }

  Widget _status(_Deployment data) {
    final text = Theme.of(context).textTheme;
    return DecoratedBox(
      decoration: BoxDecoration(
        color: PhoneColors.tint,
        borderRadius: BorderRadius.circular(14),
      ),
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Wrap(
              spacing: 8,
              runSpacing: 4,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Icon(data.live ? Icons.sensors : Icons.sensors_off,
                    color: PhoneColors.link, size: 20),
                Text(_deliveryPreview(data.live), style: text.titleSmall),
                Text(data.signup ? '已开放注册' : '仅限邀请注册', style: text.bodySmall),
              ]),
          const SizedBox(height: 6),
          Text(
              '密钥服务${data.keyReady ? "已就绪" : "未就绪"} · 邮件服务器${data.smtpReady ? "已就绪" : "未就绪"}'),
          const SizedBox(height: 4),
          Text('是否真实投递取决于发送时的开关和渠道状态。保存不会发送验证码或更改部署开关。', style: text.bodySmall),
        ]),
      ),
    );
  }

  Widget _card(List<Widget> children) => Card(
        color: Colors.white,
        margin: EdgeInsets.zero,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16),
          side: const BorderSide(color: PhoneColors.line),
        ),
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              spacing: 14,
              children: children),
        ),
      );

  Widget _settings() {
    final row = _saved;
    return _card([
      SwitchListTile(
        contentPadding: EdgeInsets.zero,
        title: Text(_email ? '启用邮箱投递' : '启用短信投递'),
        subtitle: Text(row == null
            ? '尚未配置 · 版本 0'
            : '${row.vendor.label} · ${row.enabled ? "已启用" : "已停用"} · 版本 ${row.version}'),
        value: _enabled,
        onChanged:
            _busy || _clear ? null : (value) => _edit(() => _enabled = value),
      ),
      if (_switching)
        Text('保存后将替换${row!.vendor.label}，切换厂商不会重置短信已用额度。',
            style: const TextStyle(color: PhoneColors.link)),
      _input(_signature, _email ? '发件邮箱' : '短信签名',
          keyboard: _email ? TextInputType.emailAddress : TextInputType.text),
      if (!_email)
        _input(_template, _tencent ? '模板 ID' : '模板代码',
            hint: _tencent ? '仅限数字' : '字母、数字或下划线',
            keyboard: _tencent ? TextInputType.number : TextInputType.text),
      if (_tencent)
        _input(_appId, '应用 ID',
            hint: '短信 SDK App ID', keyboard: TextInputType.number),
      _input(_limit, '24 小时上限（次）',
          hint: '1 至 10000', keyboard: TextInputType.number),
      Text('本渠道从首次计数起算 24 小时，投递失败也占用额度。',
          style: Theme.of(context).textTheme.bodySmall),
    ]);
  }

  Widget _credentials(_Deployment data) {
    final smtpMissing = _email && !data.smtpReady;
    final help = switch ((_switching, _hasKey)) {
      _ when smtpMissing => '邮件服务器未部署，暂不能写入邮箱凭据。部署后请刷新配置。',
      (true, true) => '不能沿用${_saved!.vendor.label}的凭据，请重填或清除旧凭据。',
      (_, true) => '已存凭据不会回显。两项留空保留原值，成对填写可替换。',
      _ => '尚未配置。启用前请填写两项凭据，保存后不会回显。',
    };
    return _card([
      Text('投递凭据', style: Theme.of(context).textTheme.titleMedium),
      if (!_clear)
        Text(
            [
              help,
              if (_email && _hasKey && !smtpMissing) '邮件服务器变更后须重填。',
              if (!data.keyReady) '密钥服务未就绪，暂不能写入新凭据。',
            ].join(''),
            style: Theme.of(context).textTheme.bodySmall),
      if (!_clear && data.keyReady && !smtpMissing) ...[
        _input(_keyId, _vendor.idLabel, private: true),
        _input(_secret, _vendor.secretLabel, private: true),
      ],
      if (_hasKey)
        CheckboxListTile(
          contentPadding: EdgeInsets.zero,
          controlAffinity: ListTileControlAffinity.leading,
          title: const Text('停用并清除旧凭据'),
          subtitle: _clear
              ? const Text('保存后无法恢复，重新启用须重填。',
                  style: TextStyle(color: PhoneColors.danger))
              : null,
          value: _clear,
          onChanged: _busy
              ? null
              : (value) => _edit(() {
                    _clear = value == true;
                    if (_clear) {
                      _enabled = false;
                      _forgetSecrets();
                    }
                  }),
        ),
    ]);
  }

  @override
  Widget build(BuildContext context) {
    final data = _data;
    return Scaffold(
      appBar: AppBar(title: const Text('验证码投递渠道'), actions: [
        IconButton(
          tooltip: '刷新配置',
          onPressed: _busy || _expired ? null : _change,
          icon: const Icon(Icons.refresh),
        ),
      ]),
      body: SafeArea(
        child: Align(
          alignment: Alignment.topCenter,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 640),
            child: SingleChildScrollView(
              controller: _scroll,
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 28),
              keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  spacing: 14,
                  children: [
                    if (data == null && _busy) const LinearProgressIndicator(),
                    if (data != null) ...[
                      if (_notice != null) _message(_notice!),
                      _status(data),
                      Wrap(spacing: 8, children: [
                        for (final vendor in _Vendor.values)
                          ChoiceChip(
                            label: Text(vendor.label),
                            showCheckmark: false,
                            selectedColor: PhoneColors.selected,
                            selected: vendor == _vendor,
                            onSelected: _busy ? null : (_) => _change(vendor),
                          ),
                      ]),
                      _settings(),
                      KeyedSubtree(
                          key: _credentialKey, child: _credentials(data)),
                    ],
                    if (_error != null) _message(_error!, error: true),
                    if (data != null)
                      FilledButton.icon(
                        onPressed: _busy ? null : _save,
                        icon:
                            const Icon(Icons.verified_user_outlined, size: 18),
                        label: const Text('保存配置'),
                        style: FilledButton.styleFrom(
                            minimumSize: const Size(48, 48)),
                      )
                    else if (!_busy && !_expired)
                      OutlinedButton(
                          onPressed: _load, child: const Text('刷新重试')),
                  ]),
            ),
          ),
        ),
      ),
    );
  }
}
