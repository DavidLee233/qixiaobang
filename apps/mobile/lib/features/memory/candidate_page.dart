// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/resource.dart';
import '../../core/widgets.dart';
import 'memory_page.dart' show categoryLabels;
import '../tasks/task_usage_page.dart';

/// 候选由本人来源和服务端版本决定，确认只提交 ID/版本，不让客户端重写事实。
class MemoryCandidatePage extends StatelessWidget {
  final Repository repository;
  const MemoryCandidatePage({super.key, required this.repository});
  @override
  Widget build(BuildContext context) => DataPage(
        title: '自动记忆候选',
        model: ResourceModel(repository, '/memory-candidates'),
        content: (c, m) => Column(children: [
          const Text('开启自动提取并选择记录方式后，可在对话中明确声明：'
              '请记住：经营；回款方式=按月结算。本地处理无需模型；普通对话不会自动发给模型。'),
          if (m.data is Map && m.data['model_extraction_enabled'] == true)
            const Text('普通陈述可逐条授权模型提取，可能消耗帮豆；模型提取结果始终需要本人确认。'),
          const Text('候选需确认后才进入记忆；自动记录仅接收无冲突的明确事实。'
              '与已有记忆冲突时，请先在记忆管理中核对，系统不会覆盖原内容。'),
          if (rows(m.data).isEmpty)
            const Padding(padding: EdgeInsets.all(24), child: Text('暂无记忆候选')),
          for (final row in rows(m.data))
            Card(
                child: Padding(
              padding: const EdgeInsets.all(16),
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(switch (row['status']) {
                      'queued' => '等待处理',
                      'pending' => '待你确认',
                      'accepted' => '已记录',
                      'rejected' => '已拒绝',
                      'suppressed' => '重复或已删除，未记录',
                      'stale' => '来源或授权已变化',
                      'unsupported' => '不属于明确事实声明',
                      _ => '暂不可处理',
                    }),
                    if (row['fact'] is Map) ...[
                      Text(categoryLabels[row['fact']['category']] ?? '事实'),
                      Text(
                          '${row['fact']['key'] ?? row['fact']['field'] ?? ''}：${row['fact']['value'] ?? ''}'),
                    ],
                    if (row['reason'] == 'memory_conflict')
                      const Text('与已有记忆冲突，请先核对已有内容'),
                    if (row['can_extract_model'] == true)
                      TextButton(
                          onPressed: m.saving
                              ? null
                              : () async {
                                  if (!await confirm(c, '授权模型提取',
                                      '仅将此候选对应的本人原文发送至平台配置的记忆提取模型，可能消耗帮豆。提取结果仍需你确认；失败或用量未知不会自动重发。是否继续？')) {
                                    return;
                                  }
                                  try {
                                    await m.mutate(
                                        'POST',
                                        '/memory-candidates/${row['id']}/extract-model',
                                        {
                                          'version': row['version'],
                                          'confirmed': true
                                        });
                                    await m.load();
                                  } catch (error) {
                                    if (c.mounted) inform(c, '$error');
                                  }
                                },
                          child: const Text('授权模型提取')),
                    if (row['model_run'] is Map) ...[
                      Text(const {
                            'queued': '模型提取已排队',
                            'running': '模型提取处理中',
                            'succeeded': '模型提取已结束，请核对候选结果',
                            'failed': '模型提取未完成',
                            'cancelled': '模型提取已停止',
                            'unknown': '模型执行结果未知，不会自动重发'
                          }[row['model_run']['status']] ??
                          '模型任务状态待确认'),
                      if (row['model_run']['usage_state'] == 'review')
                        const Text('用量待平台核对，预留暂时保留'),
                      Wrap(children: [
                        TextButton(
                            onPressed: () => Navigator.of(c).push(
                                MaterialPageRoute(
                                    builder: (_) => TaskUsagePage.memory(
                                        repository: repository,
                                        candidateId: row['id'] as String))),
                            child: const Text('查看提取用量')),
                        if (const ['queued', 'running']
                            .contains(row['model_run']['status']))
                          TextButton(
                              onPressed: m.saving
                                  ? null
                                  : () async {
                                      if (!await confirm(c, '停止模型提取',
                                          '停止后不会自动重发。已许可执行的用量可能仍需平台核对，不代表没有费用。')) {
                                        return;
                                      }
                                      try {
                                        await m.mutate(
                                            'POST',
                                            '/memory-candidates/${row['id']}/model-extraction/cancel',
                                            {
                                              'version': row['model_run']
                                                  ['version']
                                            });
                                        await m.load();
                                      } catch (error) {
                                        if (c.mounted) inform(c, '$error');
                                      }
                                    },
                              child: const Text('停止提取')),
                      ]),
                    ],
                    if (row['status'] == 'pending')
                      Wrap(children: [
                        for (final action in ['confirm', 'reject'])
                          TextButton(
                            onPressed: m.saving
                                ? null
                                : () async {
                                    if (!await confirm(
                                        c,
                                        action == 'confirm' ? '确认记忆' : '拒绝记忆',
                                        action == 'confirm'
                                            ? '将这条事实保存为记忆，后续可按次选择召回？'
                                            : '拒绝后同一事实不会自动重复加入。')) {
                                      return;
                                    }
                                    try {
                                      await m.mutate(
                                          'POST',
                                          '/memory-candidates/${row['id']}/$action',
                                          {'version': row['version']});
                                      await m.load();
                                    } catch (error) {
                                      if (c.mounted) inform(c, '$error');
                                    }
                                  },
                            child: Text(action == 'confirm' ? '确认保存' : '拒绝'),
                          ),
                      ]),
                  ]),
            )),
        ]),
      );
}
