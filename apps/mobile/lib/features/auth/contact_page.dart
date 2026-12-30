import 'dart:async';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../core/api.dart';
import '../../core/widgets.dart';

class ContactPage extends StatefulWidget {
  final Session session;
  final String mode, channel;
  const ContactPage(
      {super.key,
      required this.session,
      this.mode = 'login',
      this.channel = 'phone'});
  @override
  State<ContactPage> createState() => _ContactState();
}

class _ContactState extends State<ContactPage> {
  late String channel = widget.channel, mode = widget.mode;
  final target = TextEditingController(),
      code = TextEditingController(),
      password = TextEditingController(),
      invite = TextEditingController();
  bool byCode = false, busy = false, consent = false, visible = false;
  // 服务端按渠道和规范化地址限频，同一地址的不同用途共用冷却时间。
  // 仅在本页内存中保留未到期的记录，切换地址不重置其他倒计时。
  final _cooldowns = <(String, String), ({Timer timer, int seconds})>{};
  (String, String) get _contact => (channel, target.text.trim().toLowerCase());
  int get wait {
    final entry = _cooldowns[_contact];
    return entry == null ? 0 : entry.seconds - entry.timer.tick;
  }

  Object? error;
  bool get login => mode == 'login';
  bool get bind => mode == 'bind';
  bool get signup => mode == 'register';
  bool get phone => channel == 'phone';
  String get title => switch (mode) {
        'register' => '注册账号',
        'reset' => '找回密码',
        'bind' => phone ? '绑定手机号' : '绑定邮箱',
        _ => '登录企小帮'
      };
  Json get address => {'channel': channel, 'target': target.text.trim()};
  Session get session => widget.session;
  @override
  void dispose() {
    for (final entry in _cooldowns.values) {
      entry.timer.cancel();
    }
    for (final c in [target, code, password, invite]) {
      c.dispose();
    }
    super.dispose();
  }

  void change(String next) {
    setState(() {
      mode = next;
      error = null;
      password.clear();
      invite.clear();
      code.clear();
      consent = false;
      visible = false;
    });
  }

  Future<void> run(Future<void> Function() action) async {
    if (busy) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      await action();
    } catch (e) {
      if (mounted) setState(() => error = e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  void validate() {
    if (!(phone
            ? RegExp(r'^1[3-9][0-9]{9}$')
            : RegExp(r'^[^@\s]+@[^@\s]+\.[^@\s]+$'))
        .hasMatch(target.text.trim())) {
      throw ApiFailure(phone ? '请填写中国大陆手机号' : '请填写有效的邮箱地址');
    }
  }

  Future<void> send() async {
    validate();
    if (wait > 0) return;
    final contact = _contact;
    final result = await session.api
        .call('POST', '/auth/codes', body: {...address, 'purpose': mode});
    if (!mounted) return;
    code.clear();
    final retry = result is Map ? result['retry_after'] : null;
    final seconds = retry is int && retry > 0 ? retry : 60;
    final timer = Timer.periodic(const Duration(seconds: 1), (t) {
      if (t.tick >= seconds) {
        t.cancel();
        _cooldowns.remove(contact);
      }
      if (contact == _contact) setState(() {});
    });
    _cooldowns[contact] = (timer: timer, seconds: seconds);
    await inform(context, '验证码已发送，5 分钟内有效');
  }

  Future<void> legal(String kind, String label) async {
    final data = await session.api.call('GET', '/settings/legal/$kind');
    if (mounted) {
      await showDialog<void>(
          context: context,
          builder: (c) => AlertDialog(
                  title: Text(label),
                  content: SingleChildScrollView(
                      child: Text(data['content'] as String)),
                  actions: [
                    TextButton(
                        onPressed: () => Navigator.pop(c),
                        child: const Text('关闭'))
                  ]));
    }
  }

  Future<void> submit() async {
    validate();
    if ((!login || byCode) && code.text.length != 6) {
      throw ApiFailure('请输入六位验证码');
    }
    if ((!login || !byCode) &&
        (password.text.runes.length < 10 || password.text.runes.length > 256)) {
      throw ApiFailure('密码需为 10–256 个字符');
    }
    // 与服务端 validate_new 一致：仅长度下限忽略首尾空白，字符种类、
    // 纯十进制数字判断和实际提交均使用原文。登录和绑定可沿用旧密码。
    if (signup || mode == 'reset') {
      final value = password.text;
      if (value.trim().runes.length < 10) {
        throw ApiFailure('密码去掉首尾空格后至少需要 10 位');
      }
      if (RegExp(r'^\p{Nd}+$', unicode: true).hasMatch(value)) {
        throw ApiFailure('密码不能全为数字');
      }
      if (value.runes.toSet().length < 4) {
        throw ApiFailure('密码至少需要 4 种不同字符');
      }
    }
    if (signup && !consent) throw ApiFailure('请先阅读并同意用户协议和隐私政策');
    final body = {
      ...address,
      if (!login || byCode) 'code': code.text,
      if (!login || !byCode) 'password': password.text,
      if (signup) 'consent': true,
      if (signup && invite.text.trim().isNotEmpty)
        'invite_token': invite.text.trim()
    };
    if (login || signup) {
      try {
        await session.signIn(
            signup ? '/auth/register' : '/auth/contact-login', body);
      } on ApiFailure catch (e) {
        if (!login || !byCode || e.code != 'DEVICE_LIMIT') rethrow;
        // 登录验证码在设备名额检查前已消费，不能重试旧码或自动退出设备。
        if (!mounted) return;
        code.clear();
        throw ApiFailure('登录设备已达上限，请先退出旧设备，再重新获取验证码登录。',
            code: e.code, status: e.status, requestId: e.requestId);
      }
      if (mounted) Navigator.popUntil(context, (r) => r.isFirst);
    } else {
      await session.api.call(
          'POST', bind ? '/auth/contacts' : '/auth/reset-password',
          body: body);
      if (!mounted) return;
      if (bind) {
        Navigator.pop(context, true);
        return;
      }
      change('login');
      byCode = false;
      await inform(context, '密码已重置，所有设备已退出。请使用新密码登录。');
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
      appBar: AppBar(),
      body: Center(
          child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 470),
              child: ListView(
                  shrinkWrap: true,
                  padding: const EdgeInsets.fromLTRB(24, 8, 24, 32),
                  children: [
                    Text(title,
                        style: Theme.of(context)
                            .textTheme
                            .headlineMedium
                            ?.copyWith(fontWeight: FontWeight.w600)),
                    const SizedBox(height: 10),
                    Text(bind
                        ? '绑定后，可使用此方式登录当前账号。'
                        : signup
                            ? '已有账号？登录后在「账号与安全」中绑定另一种登录方式。'
                            : '手机号与邮箱均可使用，登录后同步云端资料。'),
                    const SizedBox(height: 26),
                    if (!bind) ...[
                      SegmentedButton<String>(
                          showSelectedIcon: false,
                          segments: const [
                            ButtonSegment(
                                value: 'phone',
                                label: Text('手机号'),
                                icon: Icon(Icons.phone_android)),
                            ButtonSegment(
                                value: 'email',
                                label: Text('邮箱'),
                                icon: Icon(Icons.mail_outline))
                          ],
                          selected: {channel},
                          onSelectionChanged: busy
                              ? null
                              : (v) {
                                  channel = v.single;
                                  target.clear();
                                  change(mode);
                                }),
                      const SizedBox(height: 20)
                    ],
                    TextField(
                        enabled: !busy,
                        controller: target,
                        onChanged: (_) => setState(() {
                              code.clear();
                              error = null;
                            }),
                        inputFormatters: phone
                            ? [
                                FilteringTextInputFormatter.deny(
                                    RegExp(r'^\s*\+86\s*'))
                              ]
                            : null,
                        keyboardType: phone
                            ? TextInputType.phone
                            : TextInputType.emailAddress,
                        autocorrect: false,
                        decoration: InputDecoration(
                            labelText: phone ? '中国大陆手机号' : '邮箱地址',
                            prefixText: phone ? '+86  ' : null)),
                    if (!login || byCode) ...[
                      const SizedBox(height: 16),
                      TextField(
                          enabled: !busy,
                          controller: code,
                          keyboardType: TextInputType.number,
                          autofillHints: const [AutofillHints.oneTimeCode],
                          inputFormatters: [
                            FilteringTextInputFormatter.digitsOnly,
                            LengthLimitingTextInputFormatter(6)
                          ],
                          decoration: InputDecoration(
                              labelText: '六位验证码',
                              suffixIcon: TextButton(
                                  onPressed:
                                      busy || wait > 0 ? null : () => run(send),
                                  child: Text(
                                      wait > 0 ? '${wait}s 后重发' : '获取验证码'))))
                    ],
                    if (!login || !byCode) ...[
                      const SizedBox(height: 16),
                      TextField(
                          enabled: !busy,
                          controller: password,
                          obscureText: !visible,
                          enableSuggestions: false,
                          autocorrect: false,
                          decoration: InputDecoration(
                              labelText: bind
                                  ? '当前账号密码'
                                  : login
                                      ? '密码'
                                      : '设置新密码',
                              helperText: signup || mode == 'reset'
                                  ? '去掉首尾空格后至少 10 位，不能全为数字，至少 4 种不同字符'
                                  : null,
                              helperMaxLines: 4,
                              suffixIcon: IconButton(
                                  tooltip: visible ? '隐藏密码' : '显示密码',
                                  onPressed: () =>
                                      setState(() => visible = !visible),
                                  icon: Icon(visible
                                      ? Icons.visibility_off
                                      : Icons.visibility))))
                    ],
                    if (login)
                      Wrap(alignment: WrapAlignment.spaceBetween, children: [
                        TextButton(
                            onPressed: busy
                                ? null
                                : () {
                                    byCode = !byCode;
                                    change('login');
                                  },
                            child: Text(byCode ? '使用密码登录' : '使用验证码登录')),
                        TextButton(
                            onPressed: busy ? null : () => change('reset'),
                            child: const Text('忘记密码'))
                      ]),
                    if (signup) ...[
                      const SizedBox(height: 16),
                      TextField(
                          enabled: !busy,
                          controller: invite,
                          autocorrect: false,
                          obscureText: true,
                          decoration:
                              const InputDecoration(labelText: '邀请令牌（邀请制必填）')),
                      Wrap(
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            Checkbox(
                                value: consent,
                                onChanged: busy
                                    ? null
                                    : (v) =>
                                        setState(() => consent = v == true)),
                            const Text('我已阅读并同意'),
                            for (final pair in const {
                              'terms': '用户协议',
                              'privacy': '隐私政策'
                            }.entries)
                              TextButton(
                                  onPressed: busy
                                      ? null
                                      : () => run(
                                          () => legal(pair.key, pair.value)),
                                  child: Text(pair.value))
                          ])
                    ],
                    if (error != null)
                      Semantics(
                          liveRegion: true,
                          child: Text('$error',
                              style: TextStyle(
                                  color: Theme.of(context).colorScheme.error))),
                    const SizedBox(height: 20),
                    FilledButton(
                        onPressed: busy ? null : () => run(submit),
                        child: Text(busy
                            ? '处理中…'
                            : bind
                                ? '确认绑定'
                                : login
                                    ? '登录'
                                    : signup
                                        ? '注册并登录'
                                        : '重置密码')),
                    if (!bind)
                      TextButton(
                          onPressed: busy
                              ? null
                              : () => change(login ? 'register' : 'login'),
                          child: Text(login ? '注册新账号' : '返回登录')),
                  ]))));
}
