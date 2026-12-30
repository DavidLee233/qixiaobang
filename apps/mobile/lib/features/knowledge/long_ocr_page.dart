// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/resource.dart';
import 'document_preview_page.dart';
import 'long_ocr_model.dart';
import 'long_ocr_task.dart';

class LongOcrPage extends StatefulWidget {
  final Repository repository;
  final String fileId;
  const LongOcrPage(
      {super.key, required this.repository, required this.fileId});

  @override
  State<LongOcrPage> createState() => _LongOcrPageState();
}

class _LongOcrPageState extends State<LongOcrPage> {
  late final model = LongOcrModel(widget.repository, widget.fileId);
  static const notices = {
    'ocr_timeout': '本页识别超时。',
    'ocr_busy': '识别服务正忙。',
    'ocr_runtime_unavailable': '识别组件未就绪，请联系管理员。',
    'ocr_interrupted': '本页处理被中断。',
    'ocr_route_changed': '外部服务配置已变化，原任务无法恢复。请刷新后重新选择识别方式。',
    'ocr_budget_exhausted': '外部识别额度已用尽，请在额度恢复后再试。',
    'ocr_service_unavailable': '外部识别服务暂不可用，请稍后再试。',
    'ocr_invalid': '文件或识别结果异常，请核对原件。',
    'ocr_limit_exceeded': '页数、图像或正文超限，请拆分文件。',
    'ocr_no_text': '有页面没有识别到文字，请核对是否有空白页。',
    'ocr_low_confidence': '部分文字不够清晰，请使用更清晰的扫描件。',
    'ocr_access_revoked': '处理授权已变化。',
    'ocr_source_changed': '原文件已变化或不可用。',
  };

  @override
  void initState() {
    super.initState();
    model.request();
  }

  @override
  void didUpdateWidget(covariant LongOcrPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(widget.repository, oldWidget.repository) ||
        widget.fileId != oldWidget.fileId) {
      model.invalidate();
    }
  }

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  Future<void> confirm(String action, String title, String detail,
      {ExternalOcrOffer? offer}) async {
    final current = model.task;
    final resume = action == 'resume';
    final host = resume ? current?.externalHost : offer?.host;
    bool valid() =>
        mounted &&
        model.allowed(action) &&
        identical(current, model.task) &&
        (offer == null || identical(offer, model.offer));
    if (!valid()) return;
    final notice = host == null
        ? detail
        : '$detail\n\n服务器会将扫描件逐页转为单页 PNG 图片，发送至外部服务\n'
            'https://$host/v1/ocr\n'
            '最多 32 页，按页请求可能产生费用。手动恢复可能重复计费。'
            '不会自动切换到本地识别。完成后还需逐页核对并再次确认入库。';
    final ok = await showDialog<bool>(
        context: context,
        builder: (ctx) => AnimatedBuilder(
            animation: model,
            builder: (_, __) => AlertDialog(
                    scrollable: true,
                    title: Text(title),
                    content: Text(valid() ? notice : '当前授权已失效，请返回后重新核对。'),
                    actions: [
                      TextButton(
                          onPressed: () => Navigator.pop(ctx, false),
                          child: const Text('返回')),
                      FilledButton(
                          onPressed:
                              valid() ? () => Navigator.pop(ctx, true) : null,
                          child: Text(host == null
                              ? '确认'
                              : (resume ? '授权并继续' : '授权并开始'))),
                    ])));
    if (ok != true || !valid()) return;
    if (offer != null) {
      await model.startExternal(offer);
    } else if (resume && current!.external) {
      await model.resumeExternal(current);
    } else {
      await model.request(action);
    }
  }

  Future<void> review(LongOcrTask task) async {
    if (!model.session.active || model.busy) return;
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => DocumentPreviewPage(
                repository: widget.repository,
                fileId: widget.fileId,
                ocr: true,
                longJobId: task.id,
                externalHost: task.externalHost)));
    if (mounted) await model.request();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
      appBar: AppBar(title: const Text('长扫描件 OCR')),
      body: AnimatedBuilder(
          animation: model,
          builder: (context, _) {
            if (!model.session.active) {
              return const Center(child: Text('身份或服务地址已变化，请返回文件列表。'));
            }
            final task = model.task;
            final offer = model.offer;
            return ListView(padding: const EdgeInsets.all(20), children: [
              Text('逐页识别', style: Theme.of(context).textTheme.titleLarge),
              const SizedBox(height: 8),
              const Text('支持 1–32 页中英印刷体 PDF，最大 10 MiB。可离开本页，稍后从同一文件查看进度。'),
              const SizedBox(height: 20),
              Card(
                  child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: [
                            if (model.busy) const LinearProgressIndicator(),
                            if (model.error != null) Text(model.error!),
                            if (model.loaded && task == null)
                              const Text('尚未开始识别'),
                            if (task != null) ...[
                              Text(LongOcrTask.statuses[task.status]!,
                                  style:
                                      Theme.of(context).textTheme.titleMedium),
                              Text(task.external
                                  ? '外部识别 · ${task.externalHost}'
                                  : '服务器本地识别'),
                              if (task.external)
                                const Text('外部服务可能按页收费，不会自动切换到本地识别。'),
                              if (!task.finished) ...[
                                const SizedBox(height: 12),
                                if (task.total > 0)
                                  LinearProgressIndicator(
                                      value: task.done / task.total),
                                Text(task.total == 0
                                    ? '尚未确认总页数'
                                    : '已完成 ${task.done} / ${task.total} 页'),
                                Text('第 ${task.attempt} 次尝试 · 最多 3 次'),
                                Text(
                                    '草稿到期：${task.expires.toLocal().toString().substring(0, 16)}'),
                              ],
                              if (notices[task.reason] != null)
                                Text(notices[task.reason]!),
                              if (task.status == 'failed')
                                Text(task.resumable
                                    ? task.external
                                        ? '可从第 ${task.done + 1} 页继续，手动恢复可能重复计费。'
                                        : '可从第 ${task.done + 1} 页继续，已完成页无需重识别。'
                                    : '不能继续本次识别，未保留部分正文。'),
                            ],
                            TextButton.icon(
                                onPressed:
                                    model.busy ? null : () => model.request(),
                                icon: const Icon(Icons.refresh),
                                label: const Text('刷新进度')),
                          ]))),
              const SizedBox(height: 12),
              if (model.allowed('start')) ...[
                FilledButton(
                    onPressed: () => confirm('start', '确认本地逐页识别',
                        '服务器将在本地识别原件，不发送第三方，临时保存识别内容 24 小时。不会自动入库或写入记忆。是否开始？'),
                    child: Text(offer != null || task?.external == true
                        ? '使用本地识别'
                        : task == null
                            ? '开始识别'
                            : '重新开始识别')),
                if (offer != null) ...[
                  const SizedBox(height: 12),
                  Text('可选外部服务 · ${offer.host}\n逐页发送图片，可能按页收费。'),
                  OutlinedButton(
                      onPressed: () => confirm('start', '授权外部识别',
                          '将从第 1 页开始识别，草稿保留 24 小时。不会自动入库或写入记忆。',
                          offer: offer),
                      child: const Text('使用外部识别')),
                ] else if (task?.external == true)
                  const Text('如需重新使用外部识别，请刷新进度查看当前可用服务。'),
              ],
              if (task != null && model.allowed('resume'))
                FilledButton(
                    onPressed: () => confirm(
                        'resume',
                        task.external ? '再次授权外部识别' : '继续识别',
                        '从第 ${task.done + 1} 页恢复，草稿到期时间不变。'),
                    child: Text(task.external ? '继续外部识别' : '继续识别')),
              if (task?.status == 'ready')
                FilledButton(
                    onPressed: model.busy ? null : () => review(task!),
                    child: const Text('核对并入库')),
              if (model.allowed('cancel'))
                TextButton(
                    onPressed: () => confirm(
                        'cancel',
                        '清除识别草稿',
                        '将停止此任务并清除临时识别内容。原文件和已入库的知识不受影响。'
                            '${task!.external ? '已发送的图片无法撤回，已发出的请求仍可能计费。' : ''}'),
                    child: const Text('取消并清除草稿')),
              const SizedBox(height: 12),
              const Text('草稿从开始识别起保留 24 小时。全部页面识别完成后，请逐页核对，再决定是否加入知识库。'),
            ]);
          }));
}
