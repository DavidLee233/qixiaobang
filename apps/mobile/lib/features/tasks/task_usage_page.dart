// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';
import 'report_plan.dart';

/// 本人阶段计量只读视图；未知值保持未提供，不在手机计算或修改扣费。
class TaskUsagePage extends StatefulWidget {
  final Repository repository;
  final String taskId;
  final bool memoryExtraction;
  final bool semanticRecall;
  const TaskUsagePage(
      {super.key, required this.repository, required this.taskId})
      : memoryExtraction = false,
        semanticRecall = false;
  const TaskUsagePage.memory(
      {super.key, required this.repository, required String candidateId})
      : taskId = candidateId,
        memoryExtraction = true,
        semanticRecall = false;
  const TaskUsagePage.semantic(
      {super.key, required this.repository, required String runId})
      : taskId = runId,
        memoryExtraction = false,
        semanticRecall = true;

  @override
  State<TaskUsagePage> createState() => _TaskUsageState();
}

class _TaskUsageState extends State<TaskUsagePage> {
  static const _expired = '账号或服务地址已变化，请重新打开任务用量页面。';
  late final repository =
      TaskSessionRepository(widget.repository, expiredMessage: _expired);

  @override
  Widget build(BuildContext context) => DataPage(
      title: '任务用量',
      model: ResourceModel(
          repository,
          widget.semanticRecall
              ? '/chat-runs/${widget.taskId}/memory-usage'
              : widget.memoryExtraction
                  ? '/memory-candidates/${widget.taskId}/model-extraction/usage'
                  : '/tasks/${widget.taskId}/usage'),
      content: (_, model) => !repository.active
          ? const Text(_expired)
          : Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              const Text('预留是执行预算，结算后释放剩余部分。未知用量会保留预留，交由平台核对，不会自动重发任务。'),
              if (rows(model.data).isEmpty)
                const Padding(
                    padding: EdgeInsets.all(20), child: Text('尚无阶段预留或计量记录')),
              for (final item in rows(model.data))
                Card(
                    child: Padding(
                        padding: const EdgeInsets.all(16),
                        child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(const {
                                    'report': '报告生成',
                                    'transcribe': '音频转写',
                                    'minutes': '会议纪要',
                                    'memory_extraction': '记忆提取',
                                    'memory_embedding': '记忆向量检索',
                                    'memory_rerank': '记忆结果重排'
                                  }[item['stage']] ??
                                  '任务阶段'),
                              if (item['stage'] == 'transcribe' &&
                                  item['segment_index'] is int)
                                Text(
                                    '录音分段 ${(item['segment_index'] as int) + 1}'),
                              // 报告章号与音频段号是独立契约；仅展示服务端
                              // 返回的 0 基章号，不改变阶段或重算任何账务。
                              if (reportSectionLabel(item) != null)
                                Text(reportSectionLabel(item)!),
                              Text(const {
                                    'held': '预算已预留',
                                    'dispatched': '已许可执行',
                                    'review': '用量待核对',
                                    'settled': '已结算',
                                    'released': '预留已释放'
                                  }[item['state']] ??
                                  '状态待确认'),
                              Text('用量日期：${item['quota_day']}'),
                              Text('预留：${item['reserved_points']} 帮豆'),
                              if (item['unit'] == 'audio_ms')
                                Text('音频用量：${item['audio_ms'] ?? '未提供'} 毫秒')
                              else if (item['unit'] == 'request')
                                Text('请求用量：${item['request_count'] ?? '未提供'} 次')
                              else ...[
                                Text(
                                    '输入 tokens：${item['input_tokens'] ?? '未提供'}'),
                                Text(
                                    '输出 tokens：${item['output_tokens'] ?? '未提供'}')
                              ],
                              Text('结算帮豆：${item['settled_points'] ?? '尚未结算'}'),
                            ])))
            ]));
}
