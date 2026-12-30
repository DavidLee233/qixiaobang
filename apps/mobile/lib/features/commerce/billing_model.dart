import '../../core/api.dart';
import '../../core/resource.dart';

/// 订单列表和筛选器共用状态。撤权只说明权益终止，退款进度另看累计金额。
const orderStates = {
  'pending_payment': '待支付',
  'paid': '已支付',
  'partially_refunded': '部分退款',
  'refunded': '已全额退款',
  'revoked': '权益已撤销',
  'cancelled': '已取消',
};

/// 订单和核对回执都返回人民币分。只校验同一份响应，不用套餐原价或上一页
/// 的金额补缺，也不在手机上累加事件。两次读取之间可能又有退款到账。
class OrderAmounts {
  final int paidMinor, refundedMinor, netMinor;
  const OrderAmounts._(this.paidMinor, this.refundedMinor, this.netMinor);

  static OrderAmounts? tryRead(Map data) {
    final paid = data['paid_minor'];
    final refunded = data['refunded_minor'];
    final net = data['net_minor'];
    if (paid is! int ||
        refunded is! int ||
        net is! int ||
        refunded < 0 ||
        net < 0 ||
        paid - refunded != net) {
      return null;
    }
    final consistent = switch (data['state']) {
      'partially_refunded' => refunded > 0 && net > 0,
      'refunded' => net == 0 && refunded > 0,
      'revoked' => net > 0,
      'paid' => paid > 0 && refunded == 0,
      // 已有付款凭证但仍待同步时，订单和账单都尚未计入已付。
      'pending_payment' || 'cancelled' => paid == 0,
      _ => false,
    };
    return consistent ? OrderAmounts._(paid, refunded, net) : null;
  }
}

/// 只认本人订单的服务端沙盒回执。支付状态与订阅有效期分开，已支付不等于尚未过期。
class PaymentReview {
  final String state;
  final bool verified;
  final bool pending;
  final OrderAmounts amounts;
  final int refundCount, matchedRefundCount;
  const PaymentReview._(this.state, this.verified, this.pending, this.amounts,
      this.refundCount, this.matchedRefundCount);

  factory PaymentReview.read(dynamic data, String id) {
    if (data is! Map ||
        data['sandbox'] != true ||
        data['order_id'] != id ||
        data['verified'] is! bool ||
        data['needs_reconciliation'] is! bool ||
        !orderStates.containsKey(data['state']) ||
        data['needs_reconciliation'] !=
            (data['state'] == 'pending_payment' && data['verified'] == true)) {
      throw ApiFailure('订单核对结果不完整，请刷新账单。');
    }
    // 服务端按 refund_id 去重，同一事件被两个渠道确认也只算一笔。
    // 旧整单退款可以没有增量记录，不能根据笔数反推是否退满或是否允许恢复。
    final amounts = OrderAmounts.tryRead(data);
    final count = data['refund_count'];
    final matched = data['matched_refund_count'];
    if (amounts == null ||
        count is! int ||
        matched is! int ||
        matched < 0 ||
        matched > count ||
        count > amounts.refundedMinor ||
        (amounts.refundedMinor > 0 && amounts.netMinor > 0 && count == 0)) {
      throw ApiFailure('订单金额或退款笔数异常，请重新核对。');
    }
    return PaymentReview._(data['state'] as String, data['verified'] as bool,
        data['needs_reconciliation'] as bool, amounts, count, matched);
  }

  // 待同步和部分退款都可按原周期恢复。即使净额仍为正，撤权也不允许恢复。
  bool get canRestore =>
      verified && (pending || state == 'paid' || state == 'partially_refunded');
  String get message {
    if (!verified) return '暂无已核验的付款凭证，不能恢复权益。';
    return switch (state) {
      'paid' => '付款已核验。可在「周期权益」查看有效期，已过期月份不会补发。',
      'partially_refunded' => '订单已部分退款，保留原周期权益。恢复不会延长有效期或补发已过期月份。',
      'refunded' => '这笔订单已全额退款，权益已终止。',
      'revoked' => amounts.refundedMinor > 0
          ? '订单已部分退款，权益已撤销，不能恢复。'
          : '权益已撤销，不能恢复。尚未确认退款。',
      'cancelled' => '订单已取消，不能恢复权益。',
      _ => '已核验付款，权益待同步。'
    };
  }
}

/// 汇总由服务端计算，不遍历客户端分页凑总数。金额保留整数最小币种单位，
/// 时间筛选发送带时区的左闭右开区间。翻页保留同一筛选及汇总口径。
class BillingModel extends ResourceModel {
  dynamic summary;
  Object? summaryError;
  bool summaryLoading = false;
  int _summaryGeneration = 0;
  BillingModel(super.repository, super.path);
  Future<PaymentReview> review(String id, {bool restore = false}) async {
    final base = '/commerce/orders/${Uri.encodeComponent(id)}';
    final data = restore
        ? await mutate('POST', '$base/restore', {'confirmed': true})
        : await repository.get('$base/payment');
    return PaymentReview.read(data, id);
  }

  @override
  Future<void> load({Json? filter}) async {
    final list = super.load(filter: filter);
    if (path != '/commerce/orders') {
      await list;
      return;
    }
    final generation = ++_summaryGeneration;
    summaryLoading = true;
    summaryError = null;
    summary = null;
    signal();
    try {
      final result = await repository.get('/commerce/billing-summary', {
        for (final e in query.entries)
          if (e.key != 'offset' && e.key != 'limit') e.key: e.value,
      });
      if (generation == _summaryGeneration) {
        if (result is! Map ||
            result['currency'] != 'CNY' ||
            ![
              'paid_total_minor',
              'refunded_total_minor',
              'net_total_minor',
              'order_count'
            ].every((key) => result[key] is int)) {
          throw ApiFailure('汇总接口未提供有效总额');
        }
        summary = result;
      }
    } catch (e) {
      if (generation == _summaryGeneration) summaryError = e;
    } finally {
      if (generation == _summaryGeneration) {
        summaryLoading = false;
        signal();
      }
    }
    await list;
  }

  Future<void> apply(
      {required String kind,
      required String source,
      DateTime? start,
      DateTime? end}) async {
    if (start != null && end != null && !end.isAfter(start)) {
      throw ApiFailure('结束时间须晚于开始时间');
    }
    await load(filter: {
      'kind': kind,
      'source': source,
      if (start != null) 'since': start.toUtc().toIso8601String(),
      if (end != null) 'until': end.toUtc().toIso8601String()
    });
  }

  @override
  void dispose() {
    _summaryGeneration++;
    super.dispose();
  }
}
