// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:share_plus/share_plus.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';
import 'share_model.dart';

class SharePage extends StatefulWidget {
  final Repository repository;
  final String conversationId;
  final List<String> messageIds;
  const SharePage(
      {super.key,
      required this.repository,
      required this.conversationId,
      required this.messageIds});
  @override
  State<SharePage> createState() => _ShareState();
}

class _ShareState extends State<SharePage> {
  late final model =
      ShareModel(widget.repository, widget.conversationId, widget.messageIds);
  int days = 1;
  @override
  void initState() {
    super.initState();
    model.loadPreview();
  }

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext outerContext) => ListenableBuilder(
      listenable: model,
      builder: (c, _) => Scaffold(
          appBar: AppBar(title: const Text('预览选定消息并分享')),
          body: ListView(padding: const EdgeInsets.all(20), children: [
            Text('已选 ${widget.messageIds.length} 条消息。仅公开以下消息，不包括隐藏资料或私有引用。'),
            if (model.busy) const LinearProgressIndicator(),
            if (model.error != null) ...[
              Text('${model.error}'),
              TextButton(
                  onPressed: model.busy
                      ? null
                      : () => model.preview == null
                          ? model.loadPreview()
                          : model.create(days),
                  child: const Text('重试'))
            ],
            if (model.preview != null)
              for (final message in rows(model.preview['messages']))
                Card(
                    child: Padding(
                        padding: const EdgeInsets.all(16),
                        child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            children: [
                              Text(switch (message['role']) {
                                'user' => '用户',
                                'assistant' => '助手',
                                'system' => '系统',
                                _ => '消息',
                              }),
                              const SizedBox(height: 8),
                              SelectableText('${message['content'] ?? ''}'),
                            ]))),
            DropdownButtonFormField<int>(
                initialValue: days,
                decoration: const InputDecoration(labelText: '有效期'),
                items: const [
                  DropdownMenuItem(value: 1, child: Text('1天')),
                  DropdownMenuItem(value: 7, child: Text('7天')),
                  DropdownMenuItem(value: 30, child: Text('30天'))
                ],
                onChanged: model.busy || model.link != null
                    ? null
                    : (v) => setState(() => days = v!)),
            const SizedBox(height: 16),
            FilledButton(
                onPressed: model.busy ||
                        model.preview == null ||
                        model.link != null
                    ? null
                    : () async {
                        if (await confirm(
                            c, '确认创建只读分享', '请确认预览中没有不希望公开的内容，链接有效期为$days天。')) {
                          await model.create(days);
                        }
                      },
                child: const Text('确认创建只读链接')),
            if (model.link != null) ...[
              SelectableText(model.link!),
              TextButton.icon(
                  onPressed: () async {
                    try {
                      await Clipboard.setData(ClipboardData(text: model.link!));
                      if (c.mounted) inform(c, '阅读链接已复制');
                    } catch (e) {
                      if (c.mounted) inform(c, '复制失败：$e');
                    }
                  },
                  icon: const Icon(Icons.copy),
                  label: const Text('复制阅读链接')),
              Builder(
                  builder: (buttonContext) => FilledButton.icon(
                      onPressed: () async {
                        final box =
                            buttonContext.findRenderObject() as RenderBox?;
                        try {
                          final result = await SharePlus.instance.share(
                              ShareParams(
                                  text: model.link!,
                                  title: '企小帮只读分享',
                                  sharePositionOrigin: box == null
                                      ? null
                                      : box.localToGlobal(Offset.zero) &
                                          box.size));
                          if (buttonContext.mounted) {
                            inform(
                                buttonContext,
                                result.status == ShareResultStatus.dismissed
                                    ? '已取消系统分享'
                                    : result.status ==
                                            ShareResultStatus.unavailable
                                        ? '系统未提供分享结果，可使用复制链接'
                                        : '系统分享流程已返回；未验证收件人是否收到');
                          }
                        } catch (e) {
                          if (buttonContext.mounted) {
                            inform(buttonContext, '此平台系统分享暂不可用，请复制链接：$e');
                          }
                        }
                      },
                      icon: const Icon(Icons.share_outlined),
                      label: const Text('系统分享'))),
            ]
          ])));
}
