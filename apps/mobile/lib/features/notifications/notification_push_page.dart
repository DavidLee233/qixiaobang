import 'dart:async';

// SDK 3.50 的迁移提示不影响现有 Material API，与项目现有页面保持一致。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/resource.dart';
import '../../core/native_notifications.dart';
import '../../core/remote_notifications.dart';
import '../../core/widgets.dart';
import 'notification_push_model.dart';
import 'notification_push_repository.dart';

class NotificationPushPage extends StatefulWidget {
  final Repository repository;
  final String? notificationId;
  final RemoteNotificationsBridge? bridge;
  const NotificationPushPage(
      {super.key, required this.repository, this.notificationId, this.bridge});
  @override
  State<NotificationPushPage> createState() => _NotificationPushPageState();
}

class _NotificationPushPageState extends State<NotificationPushPage>
    with WidgetsBindingObserver {
  late final model = NotificationPushModel(
      NotificationPushRepository(widget.repository),
      bridge: widget.bridge,
      notificationId: widget.notificationId);
  Timer? watch;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    model.addListener(_changed);
    watch = Timer.periodic(
        const Duration(milliseconds: 500), (_) => model.verifySession());
    unawaited(model.refresh());
  }

  void _changed() {
    if (mounted) setState(() {});
  }

  @override
  void didUpdateWidget(covariant NotificationPushPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.repository, widget.repository) ||
        oldWidget.notificationId != widget.notificationId ||
        !identical(oldWidget.bridge, widget.bridge)) {
      model.repository.invalidate();
      model.verifySession();
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) model.verifySession();
  }

  @override
  void dispose() {
    watch?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    model.removeListener(_changed);
    model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final devices = widget.notificationId == null;
    return Scaffold(
      appBar: AppBar(title: Text(devices ? '通知设备' : '投递状态'), actions: [
        IconButton(
            tooltip: '刷新',
            onPressed: model.busy || !model.active ? null : model.refresh,
            icon: const Icon(Icons.refresh)),
      ]),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        if (model.busy) const LinearProgressIndicator(),
        if (!model.active) const Text('账号或服务地址已变化，请返回后重新打开'),
        if (model.error != null) Text(model.error!),
        if (model.outcome != null) Text(model.outcome!),
        if (devices) ...[
          Text(NativeNotifications().supported
              ? '远程通知通道未配置，真实推送未开启。站内通知和主动本地提醒仍独立使用。'
              : '远程通知通道未配置，真实推送未开启。请在站内通知记录中刷新查看。'),
          if (model.capabilities != null && !model.configured)
            const Text('本机尚无可用的原生推送 SDK，无法登记；无需填写推送令牌。'),
          if (model.capabilities != null &&
              !model.capabilities!.registrationReady)
            const Text('服务端登记能力尚未就绪。'),
          if (model.configured) const Text('当前仅有合成登记能力，不代表真实推送已开通。'),
          FilledButton(
              onPressed: !model.canRegister
                  ? null
                  : () async {
                      final approved = await confirm(context, '授权通知设备登记',
                          '同意向系统申请通知权限，并将本机安装信息与原生通道令牌登记到当前服务？当前仅支持合成通道。');
                      if (mounted) await model.register(confirmed: approved);
                    },
              child: const Text('授权并登记本机')),
          const SizedBox(height: 16),
          const Text('已登记设备'),
          if (!model.busy &&
              model.active &&
              model.error == null &&
              model.devices.isEmpty)
            const Text('暂无已登记设备'),
          for (final device in model.devices)
            Card(
                child: Padding(
                    padding: const EdgeInsets.all(12),
                    child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                              '${device.platform == 'android' ? 'Android' : 'iOS'} · ${device.channel == 'synthetic' ? '合成通道' : '通道未配置'}'),
                          Text(
                              '状态：${device.status == 'active' ? '已登记' : '已撤销'}'),
                          Text('设备编号：${device.id}'),
                          Text('安装编号：${device.installationId}'),
                          Text('版本：${device.version}'),
                          Text('更新时间：${device.updatedAt}'),
                          OutlinedButton(
                              onPressed: model.busy || device.status != 'active'
                                  ? null
                                  : () async {
                                      final approved = await confirm(
                                          context, '撤销通知设备', '撤销此设备的远程通知登记？');
                                      if (mounted && approved) {
                                        await model.revoke(device);
                                      }
                                    },
                              child: const Text('撤销设备')),
                        ]))),
        ] else ...[
          const Text(
              '通道受理、设备收件和用户打开是不同状态。客户端回执仅为原生事件上报，不能证明用户阅读内容。查看本页不会上报回执。'),
          if (!model.busy &&
              model.active &&
              model.error == null &&
              model.deliveries.isEmpty)
            const Text('暂无投递记录'),
          for (final delivery in model.deliveries)
            Card(
                child: Padding(
                    padding: const EdgeInsets.all(12),
                    child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(deliveryStateLabels[delivery.state]!),
                          Text('设备编号：${delivery.deviceId}'),
                          Text('尝试次数：${delivery.attempts}'),
                          if (delivery.nextAttemptAt != null)
                            Text('下次尝试：${delivery.nextAttemptAt}'),
                          if (delivery.acceptedAt != null)
                            Text('通道受理时间：${delivery.acceptedAt}'),
                          Text(delivery.receivedAt == null
                              ? '设备收件：暂无客户端回执'
                              : '设备收件（客户端上报）：${delivery.receivedAt}'),
                          Text(delivery.openedAt == null
                              ? '用户打开：暂无客户端回执'
                              : '用户打开（客户端上报）：${delivery.openedAt}'),
                          Text('版本：${delivery.version}'),
                        ]))),
        ],
      ]),
    );
  }
}
