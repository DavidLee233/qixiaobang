// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/api.dart';
import 'usage_review_model.dart';

class UsageReviewPage extends StatefulWidget {
  final UsageReviewModel model;
  const UsageReviewPage({super.key, required this.model});
  @override
  State<UsageReviewPage> createState() => _UsageReviewPageState();
}

class _UsageReviewPageState extends State<UsageReviewPage> {
  UsageReviewModel get model => widget.model;
  @override
  void initState() {
    super.initState();
    model.load();
  }

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  Future<void> resolve(Json pending) async {
    final details = await model.details(model.identifier(pending));
    if (!mounted || details == null || !model.active) return;
    final values = await Navigator.push<Json>(
        context,
        MaterialPageRoute(
            builder: (_) =>
                _ResolutionEditor(details: details, tasks: model.tasks)));
    if (values == null || !mounted || !model.active) return;
    await model
        .submit(UsageResolutionIntent(model.identifier(details), values));
  }

  String taskLabel(Json item) => model.tasks
      ? '任务：${item['task_id']} · 阶段：${item['stage']}'
      : '任务：${item['run_id']}';

  /// 服务端的 null 表示尚未核实，必须保留未知；只有供方明确给出零才显示零。
  String usageLabel(Json item) => model.tasks && item['unit'] == 'audio_ms'
      ? '音频 ${item['audio_ms'] ?? '未知'} 毫秒'
      : model.tasks && item['unit'] == 'request'
          ? '请求 ${item['request_count'] ?? '未知'} 次'
          : '输入 ${item['input_tokens'] ?? '未知'} · 输出 ${item['output_tokens'] ?? '未知'} tokens';

  String unitLabel(Json item) => switch (item['unit']) {
        'audio_ms' => '毫秒',
        'request' => '次',
        'token' => 'tokens',
        _ => '单位待核对',
      };

  Widget receipt(Json item) => Card(
      child: Padding(
          padding: const EdgeInsets.all(16),
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('核对回执：${item['id']}'),
            Text(taskLabel(item)),
            if (model.tasks) Text('计费记录：${item['charge_id']}'),
            Text(usageLabel(item)),
            Text(
                '已结算 ${item['charged_points']} 帮豆 · 已释放 ${item['released_points']} 帮豆'),
            if ((item['waived_points'] as num? ?? 0) > 0)
              Text('平台承担超额 ${item['waived_points']} 帮豆'),
            Text('依据编号：${item['evidence_ref']}'),
            Text('核对人：${item['operator_id']}'),
            Text('时间：${item['created_at']}')
          ])));

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (context, _) => Scaffold(
          appBar: AppBar(
              title: Text(model.tasks ? '会议与报告用量核对' : '用量核对与结案'),
              actions: [
                IconButton(
                    onPressed: model.loading || model.busy ? null : model.load,
                    tooltip: '刷新核对与回执',
                    icon: const Icon(Icons.refresh))
              ]),
          body: !model.active
              ? const Center(child: Text('登录状态已变化，请返回后重新进入'))
              : ListView(padding: const EdgeInsets.all(20), children: [
                  const Text('仅处理已产生的未知用量；不会调用模型或补发原问题。请先取得供方依据，未知费用不能当作零。'),
                  if (model.error != null)
                    Text(model.error!,
                        style: TextStyle(
                            color: Theme.of(context).colorScheme.error)),
                  if (model.loading) const LinearProgressIndicator(),
                  if (!model.loading && !model.allowed)
                    const Text('仅平台运营管理员可访问'),
                  if (model.intent != null)
                    FilledButton(
                        onPressed: model.busy
                            ? null
                            : () => model.submit(model.intent!),
                        child: const Text('重试同一结案请求')),
                  if (model.receipt != null) ...[
                    const Text('最近结案结果'),
                    receipt(model.receipt!)
                  ],
                  if (model.allowed) ...[
                    const SizedBox(height: 20),
                    const Text('待核对任务',
                        style: TextStyle(
                            fontSize: 20, fontWeight: FontWeight.w600)),
                    if (model.pending.isEmpty && !model.loading)
                      const Text('当前没有待核对任务'),
                    for (final item in model.pending)
                      Card(
                          child: ListTile(
                              title: Text(model.tasks
                                  ? taskLabel(item)
                                  : '任务 ${item['run_id']}'),
                              subtitle: Text(
                                  '用量日期 ${item['quota_day']}\n预留 ${item['reserved_points']} 帮豆'
                                  '${model.tasks ? '\n计费记录：${item['id']}\n预留用量 ${item['reserved_units'] ?? '未知'} ${unitLabel(item)}\n${usageLabel(item)}\n已结算 ${item['settled_points'] ?? '未知'} 帮豆' : ''}'),
                              isThreeLine: !model.tasks,
                              trailing: TextButton(
                                  onPressed: model.busy || model.intent != null
                                      ? null
                                      : () => resolve(item),
                                  child: const Text('核对')))),
                    const SizedBox(height: 20),
                    const Text('历史回执',
                        style: TextStyle(
                            fontSize: 20, fontWeight: FontWeight.w600)),
                    if (model.history.isEmpty && !model.loading)
                      const Text('暂无结案记录'),
                    for (final item in model.history) receipt(item),
                    Row(
                        mainAxisAlignment: MainAxisAlignment.spaceBetween,
                        children: [
                          TextButton(
                              onPressed: model.offset == 0 ||
                                      model.loading ||
                                      model.busy
                                  ? null
                                  : () {
                                      model.offset -= UsageReviewModel.pageSize;
                                      model.load();
                                    },
                              child: const Text('上一页')),
                          Text(
                              '第 ${model.offset ~/ UsageReviewModel.pageSize + 1} 页'),
                          TextButton(
                              onPressed: model.loading ||
                                      model.busy ||
                                      (model.pending.length <
                                              UsageReviewModel.pageSize &&
                                          model.history.length <
                                              UsageReviewModel.pageSize)
                                  ? null
                                  : () {
                                      model.offset += UsageReviewModel.pageSize;
                                      model.load();
                                    },
                              child: const Text('下一页'))
                        ])
                  ]
                ])));
}

class _ResolutionEditor extends StatefulWidget {
  final Json details;
  final bool tasks;
  const _ResolutionEditor({required this.details, required this.tasks});
  @override
  State<_ResolutionEditor> createState() => _ResolutionEditorState();
}

class _ResolutionEditorState extends State<_ResolutionEditor> {
  final incoming = TextEditingController(),
      outgoing = TextEditingController(),
      audio = TextEditingController(),
      requests = TextEditingController(),
      evidence = TextEditingController(),
      reason = TextEditingController();
  String action = 'settle';
  String? error;
  @override
  void dispose() {
    for (final value in [
      incoming,
      outgoing,
      audio,
      requests,
      evidence,
      reason
    ]) {
      value.dispose();
    }
    super.dispose();
  }

  bool get isAudio => widget.tasks && widget.details['unit'] == 'audio_ms';
  bool get isRequest => widget.tasks && widget.details['unit'] == 'request';
  String get unit => isAudio
      ? '毫秒'
      : isRequest
          ? '次'
          : 'tokens';

  Future<void> confirm() async {
    // 按冻结计量单位读取表单；未填写、格式错误和未知值均不能折算为零。
    // 音频请求不携带 token 字段，文本请求不携带 audio_ms，由后端重验单位和结算。
    final input = int.tryParse(incoming.text),
        output = int.tryParse(outgoing.text),
        duration = int.tryParse(audio.text),
        requestCount = int.tryParse(requests.text);
    final counts = isAudio
        ? [duration]
        : isRequest
            ? [requestCount]
            : [input, output];
    if (counts.any((n) => n == null || n < 0 || n > 1000000000000) ||
        !RegExp(r'^[A-Za-z0-9._:/-]{3,160}$').hasMatch(evidence.text.trim()) ||
        reason.text.trim().length < 5 ||
        reason.text.length > 300 ||
        (action == 'release' && counts.any((n) => n != 0))) {
      setState(() => error = '请填写核实的非负整数用量、依据编号和核对原因；确认零用量才可释放。');
      return;
    }
    final rate =
        widget.details[widget.tasks ? 'units_per_point' : 'tokens_per_point'];
    if ((widget.tasks &&
            !['audio_ms', 'token', 'request']
                .contains(widget.details['unit'])) ||
        rate is! int ||
        rate <= 0) {
      setState(() => error = '计量单位或冻结费率不可用，请返回刷新后重新核对。');
      return;
    }
    final units = isAudio
        ? duration!
        : isRequest
            ? requestCount!
            : input! + output!;
    final actual = (units + rate - 1) ~/ rate,
        held = widget.details['reserved_points'] as int;
    if ((action == 'settle' && actual > held) ||
        (action == 'settle_capped' && actual <= held)) {
      setState(() =>
          error = actual > held ? '核实费用超出预留，请明确选择平台承担超额。' : '没有超额，请选择按核实用量结算。');
      return;
    }
    final charged = actual > held ? held : actual;
    final accepted = await showDialog<bool>(
        context: context,
        builder: (c) => AlertDialog(
                title: const Text('确认结案'),
                content: Text(
                    '依据 ${evidence.text.trim()}\n${isAudio ? '音频 $duration 毫秒' : isRequest ? '请求 $requestCount 次' : '输入 $input / 输出 $output tokens'}\n结算 $charged 帮豆，释放 ${held - charged} 帮豆'
                    '${actual > held ? '\n平台承担 ${actual - held} 帮豆超额' : ''}\n本操作会留下审计回执，不能恢复旧回答，也不会重新调用模型。'),
                actions: [
                  TextButton(
                      onPressed: () => Navigator.pop(c, false),
                      child: const Text('返回核对')),
                  FilledButton(
                      onPressed: () => Navigator.pop(c, true),
                      child: const Text('确认结案'))
                ]));
    if (accepted == true && mounted) {
      Navigator.pop(context, <String, dynamic>{
        'version': widget.details['version'],
        'action': action,
        if (isAudio) 'audio_ms': duration,
        if (isRequest) 'request_count': requestCount,
        if (!isAudio && !isRequest) 'input_tokens': input,
        if (!isAudio && !isRequest) 'output_tokens': output,
        'evidence_ref': evidence.text.trim(),
        'reason': reason.text.trim()
      });
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
      appBar: AppBar(title: const Text('核对未知用量')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        Text(
            '${widget.tasks ? '任务 ${widget.details['task_id']} · 阶段 ${widget.details['stage']}\n计费记录 ${widget.details['id']}' : '任务 ${widget.details['run_id']}'}\n原用量日 ${widget.details['quota_day']}\n预留 ${widget.details['reserved_points']} 帮豆'),
        if (widget.tasks) ...[
          Text('预留用量 ${widget.details['reserved_units'] ?? '未知'} $unit'),
          Text(isAudio
              ? '原音频用量 ${widget.details['audio_ms'] ?? '未知'} 毫秒'
              : isRequest
                  ? '原请求 ${widget.details['request_count'] ?? '未知'} 次'
                  : '原输入 ${widget.details['input_tokens'] ?? '未知'} · 原输出 ${widget.details['output_tokens'] ?? '未知'} tokens'),
          Text('已结算 ${widget.details['settled_points'] ?? '未知'} 帮豆'),
          Text(
              '冻结费率：每 ${widget.details['units_per_point'] ?? '未知'} $unit / 帮豆'),
        ],
        const Text('请填写供方依据核实的用量。计量不是人民币费用；没有依据请取消，保持待核对。'),
        DropdownButtonFormField<String>(
            initialValue: action,
            decoration: const InputDecoration(labelText: '处理方式'),
            items: const [
              DropdownMenuItem(value: 'settle', child: Text('按核实用量结算')),
              DropdownMenuItem(value: 'release', child: Text('确认零用量并释放')),
              DropdownMenuItem(
                  value: 'settle_capped', child: Text('平台承担预留以外超额'))
            ],
            onChanged: (v) => setState(() => action = v!)),
        for (final entry in [
          if (isAudio) (audio, '核实音频毫秒'),
          if (isRequest) (requests, '核实请求次数'),
          if (!isAudio && !isRequest) (incoming, '核实输入 tokens'),
          if (!isAudio && !isRequest) (outgoing, '核实输出 tokens')
        ])
          Padding(
              padding: const EdgeInsets.only(top: 16),
              child: TextField(
                  controller: entry.$1,
                  keyboardType: TextInputType.number,
                  decoration: InputDecoration(labelText: entry.$2))),
        TextField(
            controller: evidence,
            maxLength: 160,
            decoration: const InputDecoration(labelText: '供方依据编号（不要填写密钥）')),
        TextField(
            controller: reason,
            minLines: 2,
            maxLines: 4,
            maxLength: 300,
            decoration: const InputDecoration(labelText: '核对原因')),
        if (error != null)
          Text(error!,
              style: TextStyle(color: Theme.of(context).colorScheme.error)),
        FilledButton(onPressed: confirm, child: const Text('查看结案确认'))
      ]));
}
