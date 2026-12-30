// 当前项目沿用标准 Flutter Material 入口。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';

/// 每条子路由独立绑定进入时身份。身份变化立即卸载正文/表单，不能仅隐藏入口。
/// 正式页面应传 Session；可选参数仅方便已有 Repository 的独立集成和合成测试。
class CapabilitySessionBoundary extends StatefulWidget {
  final Session? session;
  final Widget child;
  const CapabilitySessionBoundary(
      {super.key, required this.session, required this.child});
  @override
  State<CapabilitySessionBoundary> createState() =>
      CapabilitySessionBoundaryState();
}

class CapabilitySessionBoundaryState extends State<CapabilitySessionBoundary> {
  Json? identity;
  String? token;
  bool changed = false;
  @override
  void initState() {
    super.initState();
    identity = widget.session?.identity;
    token = widget.session?.api.token;
    widget.session?.addListener(check);
  }

  void check() {
    if (widget.session?.identity != identity ||
        widget.session?.api.token != token ||
        widget.session?.identity == null) {
      setState(() => changed = true);
    }
  }

  @override
  void dispose() {
    widget.session?.removeListener(check);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) =>
      changed || (widget.session != null && identity == null)
          ? Scaffold(
              appBar: AppBar(title: const Text('技能与 MCP')),
              body: const Padding(
                  padding: EdgeInsets.all(24),
                  child: Text('登录身份已变化，请返回后重新进入。')))
          : widget.child;
}
