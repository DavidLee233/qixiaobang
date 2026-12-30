// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/api.dart';
import 'billing_model.dart';

String _yuan(int amount) =>
    '¥${amount ~/ 100}.${(amount % 100).toString().padLeft(2, '0')}';

String planPrice(Map plan) {
  final amount = plan['price_minor'];
  if (amount is! int || amount < 0 || plan['currency'] != 'CNY') return '金额待核对';
  return _yuan(amount);
}

class _Amounts extends StatelessWidget {
  final OrderAmounts amounts;
  const _Amounts(this.amounts);

  @override
  Widget build(BuildContext context) => Wrap(
        spacing: 16,
        runSpacing: 4,
        children: [
          Text('已付 ${_yuan(amounts.paidMinor)}'),
          Text('已退款 ${_yuan(amounts.refundedMinor)}'),
          Text('净额 ${_yuan(amounts.netMinor)}'),
        ],
      );
}

/// 只读结果也保留可滚动的核对明细，便于逐项对照金额和双渠道记录。
/// 提交后的回执可能已变成撤权或全额退款，不能沿用确认前的状态或再次提交。
Future<bool> showPaymentReview(BuildContext context, PaymentReview review,
    {bool afterRestore = false}) async {
  final offerRestore = !afterRestore && review.canRestore;
  return await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
          scrollable: true,
          title: Text(offerRestore ? '恢复沙盒权益？' : '沙盒订单核对结果'),
          content: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(review.message),
              const SizedBox(height: 12),
              _Amounts(review.amounts),
              const SizedBox(height: 8),
              Text(
                  '增量退款 ${review.refundCount} 笔，其中双渠道已核对 ${review.matchedRefundCount} 笔'),
              if (review.state == 'refunded' && review.refundCount == 0)
                const Text('整单退款不计入增量退款笔数。'),
              if (offerRestore) ...[
                const SizedBox(height: 12),
                const Text('仅核对这笔订单，不会扣款或重复发放。'),
              ],
            ],
          ),
          actions: [
            TextButton(
                onPressed: () => Navigator.pop(c, false),
                child: Text(offerRestore ? '取消' : '关闭')),
            if (offerRestore)
              FilledButton(
                  onPressed: () => Navigator.pop(c, true),
                  child: const Text('确认')),
          ],
        ),
      ) ??
      false;
}

class PlanSummary extends StatelessWidget {
  final Map plan;
  const PlanSummary({super.key, required this.plan});
  @override
  Widget build(BuildContext context) {
    final months = plan['months'];
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text('${plan['name'] ?? '套餐'} · ${planPrice(plan)}',
          style: Theme.of(context).textTheme.titleMedium),
      if ((months == 1 || months == 12) && plan['points'] is int)
        Text('${months == 12 ? '年包' : '月包'} · 每月 ${plan['points']} 帮豆，到期不结转'),
      const SizedBox(height: 8),
    ]);
  }
}

class OrderSummary extends StatelessWidget {
  final Json order;
  final bool checking;
  final VoidCallback? onReview;
  const OrderSummary(
      {super.key,
      required this.order,
      required this.checking,
      required this.onReview});

  @override
  Widget build(BuildContext context) {
    final snapshot = order['snapshot'] as Map;
    final state = orderStates[order['state']] ?? '状态待核对';
    final amounts =
        snapshot['currency'] == 'CNY' ? OrderAmounts.tryRead(order) : null;
    final date = DateTime.tryParse('${order['created_at']}')?.toLocal();
    final sandbox = snapshot['sandbox'] == true;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text(sandbox ? '沙盒 · $state' : state,
          style: TextStyle(color: Theme.of(context).colorScheme.primary)),
      const SizedBox(height: 8),
      PlanSummary(plan: snapshot),
      if (amounts != null) _Amounts(amounts) else const Text('订单金额待核对'),
      const SizedBox(height: 8),
      if (date != null) Text('下单时间：${date.toString().split('.').first}'),
      SelectableText('订单号：${order['id']}'),
      if (sandbox &&
          const {1, 12}.contains(snapshot['months']) &&
          order['state'] != 'cancelled')
        OutlinedButton(
            onPressed: onReview, child: Text(checking ? '核对中…' : '核对订单与权益'))
      else if (sandbox && snapshot['months'] == null)
        const Text('历史订单未记录订阅周期，仅供查询。')
    ]);
  }
}
