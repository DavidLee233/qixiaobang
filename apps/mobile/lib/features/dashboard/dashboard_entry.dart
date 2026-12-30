// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';

/// 三种决策首页共用同一入口。登录和切换工作区都不预取企业数据。
class DashboardEntry extends StatelessWidget {
  final VoidCallback open;
  const DashboardEntry(this.open, {super.key});

  @override
  Widget build(BuildContext context) => Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: Material(
        color: PhoneColors.tint,
        shape: RoundedRectangleBorder(
            side: const BorderSide(color: PhoneColors.light),
            borderRadius: BorderRadius.circular(16)),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
            onTap: open,
            child: Padding(
                padding:
                    const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                child: Row(children: [
                  const Icon(Icons.space_dashboard_outlined,
                      color: PhoneColors.selectedInk, size: 26),
                  const SizedBox(width: 12),
                  Expanded(
                      child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                        Text('老板驾驶舱',
                            style: Theme.of(context)
                                .textTheme
                                .titleMedium
                                ?.copyWith(
                                    fontWeight: FontWeight.w600,
                                    color: PhoneColors.selectedInk)),
                        const Text('查看企业健康度与我的待办',
                            style: TextStyle(
                                color: PhoneColors.selectedInk, fontSize: 13)),
                      ])),
                  const Icon(Icons.arrow_forward_rounded,
                      color: PhoneColors.selectedInk),
                ]))),
      ));
}
