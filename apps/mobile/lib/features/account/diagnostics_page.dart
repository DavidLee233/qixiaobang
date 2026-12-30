// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/resource.dart';
import '../../core/widgets.dart';
import 'diagnostics_model.dart';

class DiagnosticsPage extends StatefulWidget {
  final Repository repository;
  const DiagnosticsPage({super.key, required this.repository});

  @override
  State<DiagnosticsPage> createState() => _DiagnosticsPageState();
}

class _DiagnosticsPageState extends State<DiagnosticsPage> {
  late final model = DiagnosticsModel(widget.repository);

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('运行诊断')),
        body: ListenableBuilder(
          listenable: model,
          builder: (context, _) => ListView(
            padding: const EdgeInsets.all(20),
            children: [
              const Text('当前内测仅用一条应用启动事件验证诊断通道，不采集历史日志。'
                  '不会提交版本号、设备信息、聊天、录音、账号口令或企业资料。'),
              const SizedBox(height: 16),
              if (!model.previewed && model.receipt == null)
                FilledButton(
                  onPressed: model.busy ? null : model.preview,
                  child: const Text('生成预览'),
                ),
              if (model.busy) const LinearProgressIndicator(),
              if (model.previewed) ...[
                const Text('待提交内容：1 条应用启动事件（app_start）'),
                const Text('技术事件已通过服务端白名单校验。'),
                const SizedBox(height: 16),
                if (model.receipt == null)
                  FilledButton(
                    onPressed: model.busy
                        ? null
                        : () async {
                            if (!await confirm(context, '提交运行诊断',
                                '仅提交预览中的 1 条应用启动事件，不包含版本号或其他资料。确认提交？')) {
                              return;
                            }
                            if (mounted) await model.submit();
                          },
                    child: const Text('确认提交诊断'),
                  ),
              ],
              if (model.error != null) Text('${model.error}'),
              if (model.receipt != null) ...[
                const Text('诊断已提交'),
                const Text('诊断回执'),
                SelectableText('回执编号：${model.receipt!['id']}'),
                const Text('状态：已接收'),
              ],
              TextButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('返回设置'),
              ),
            ],
          ),
        ),
      );
}
