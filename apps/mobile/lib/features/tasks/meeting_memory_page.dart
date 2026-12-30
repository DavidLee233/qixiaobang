// ignore_for_file: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/resource.dart';
import '../memory/candidate_page.dart';
import 'meeting_memory_model.dart';
import 'meeting_lifecycle_repository.dart';

/// 会议授权、模型外发和事实确认分开，页面不缓存转写，不自动开启设置。
class MeetingMemoryPage extends StatefulWidget {
  final Repository repository;
  final String meetingId;
  final MeetingMemoryModel? model;
  const MeetingMemoryPage(
      {super.key,
      required this.repository,
      required this.meetingId,
      this.model});
  @override
  State<MeetingMemoryPage> createState() => _MeetingMemoryPageState();
}

class _MeetingMemoryPageState extends State<MeetingMemoryPage> {
  late final model = widget.model ??
      MeetingMemoryModel(
          MeetingLifecycleRepository(widget.repository.api, widget.meetingId));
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

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (context, _) => Scaffold(
          appBar: AppBar(title: const Text('会议记忆候选')),
          body: ListView(padding: const EdgeInsets.all(20), children: [
            const Text('仅使用这份会议的有效转写原文建立待确认候选，不把纪要中的模型结论自动写成事实。'
                '建立候选不调用厂商；自然语言模型提取须在候选页另行授权，可能消耗帮豆，最终事实还需你确认。'),
            const SizedBox(height: 16),
            if (!model.active) const Text('身份或服务器已变化，请返回重新进入。'),
            if (model.busy) const LinearProgressIndicator(),
            TextButton.icon(
                onPressed: !model.active || model.busy ? null : model.load,
                icon: const Icon(Icons.refresh),
                label: const Text('刷新核对候选')),
            if (model.uncertain) const Text('提交结果尚未确认，只查询原会议候选，不会自动重复授权。'),
            if (model.error != null)
              Text(model.error!,
                  style: TextStyle(color: Theme.of(context).colorScheme.error)),
            if (model.candidates.isEmpty) ...[
              CheckboxListTile(
                  value: model.confirmed,
                  onChanged: !model.active ||
                          model.busy ||
                          !model.loaded ||
                          model.uncertain
                      ? null
                      : (value) =>
                          setState(() => model.confirmed = value == true),
                  title: const Text('授权从本会议转写建立候选，所有事实均需我确认')),
              FilledButton(
                  onPressed: model.canAuthorize ? model.authorize : null,
                  child: const Text('建立会议记忆候选')),
            ] else ...[
              const Text('已找到本会议候选。进入候选页核对状态，按需授权模型，再逐条确认事实。'),
              for (final row in model.candidates)
                Text(const {
                      'queued': '等待本地提取',
                      'pending': '待你确认',
                      'accepted': '已记录',
                      'rejected': '已拒绝',
                      'suppressed': '重复，未记录',
                      'unsupported': '需核对提取方式',
                      'stale': '来源或授权已变化'
                    }[row['status']] ??
                    '待核对'),
              FilledButton(
                  onPressed: !model.active || model.busy
                      ? null
                      : () async {
                          if (!model.active) return;
                          await Navigator.push<void>(
                              context,
                              MaterialPageRoute(
                                  builder: (_) => MemoryCandidatePage(
                                      repository: widget.repository)));
                          if (mounted && model.active) await model.load();
                        },
                  child: const Text('前往记忆候选核对')),
            ],
            const SizedBox(height: 16),
            const Text('来源删除、原音失效或授权变化后，旧候选不可确认，关联记忆不会继续召回。'),
          ])));
}
