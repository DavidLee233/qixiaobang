// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import '../tasks/report_plan.dart' show TaskSessionRepository;

/// 只保留展示和确认所需的字段。来源编号用于检查响应完整性，不查询会话原文，
/// 不随审核发回来源或主题，避免把客户端内容当作服务端已授权的事实。
class _Candidate {
  final String id, text, source;
  final int version;
  const _Candidate(this.id, this.version, this.text, this.source);

  static _Candidate? parse(dynamic row) {
    if (row is! Map) return null;
    final id = row['id'], version = row['version'];
    final text = row['text'], source = row['source_title'];
    if (id is! String ||
        !RegExp(r'^[a-zA-Z0-9_-]+$').hasMatch(id) ||
        version is! int ||
        version < 0 ||
        text is! String ||
        text.trim().isEmpty ||
        source is! String ||
        row['source_id'] is! String ||
        row['source_id'].isEmpty ||
        row['message_id'] is! String ||
        row['message_id'].isEmpty) {
      return null;
    }
    return _Candidate(id, version, text.trim(), source.trim());
  }
}

/// 关注方向和候选来自同一次授权读取，共用分页与刷新状态。复用冻结令牌、
/// 身份和端点的仓储，禁止把旧确认框的编号或迟到的响应带入新会话。
class TopicListModel extends ResourceModel {
  final TaskSessionRepository _session;
  bool _closed = false;

  TopicListModel(Repository source) : this._(TaskSessionRepository(source));
  TopicListModel._(this._session) : super(_session, '/intelligence/topics');

  @override
  Future<void> load({Json? filter}) async {
    if (_closed || saving) return;
    // 刷新失败时不能继续展示已失权的候选，也不能再次提交上次已消费的版本。
    data = null;
    await super.load(filter: filter);
  }

  Future<void> _review(_Candidate item, bool accept, Object snapshot) async {
    if (_closed || saving || loading) return;
    if (!_session.active) {
      await load();
      return;
    }
    if (!identical(data, snapshot)) return;
    try {
      // 乐观锁和记录归属由服务端复核。每次明确确认只写一次，回执异常时仅允许重读。
      await mutate('POST', '/intelligence/topic-candidates/${item.id}/review', {
        'version': item.version,
        'decision': accept ? 'accept' : 'dismiss',
        'confirmed': true,
      });
    } catch (failure) {
      if (_closed) return;
      data = null;
      error = failure is ApiFailure ? failure : ApiFailure('处理结果未确认，请刷新关注方向。');
      signal();
      return;
    }
    // 不根据本地点击增减计数。并发处理或关闭开关后，以新快照为准。
    await load();
  }

  @override
  void dispose() {
    _closed = true;
    super.dispose();
  }
}

class TopicCandidates extends StatelessWidget {
  final TopicListModel model;
  const TopicCandidates(this.model, {super.key});

  Future<void> _confirm(BuildContext context, _Candidate item, bool accept,
      Object snapshot) async {
    if (!model._session.active) {
      await model.load();
      return;
    }
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialog) => AlertDialog(
        scrollable: true,
        title: Text(accept ? '添加为关注方向？' : '忽略这条候选？'),
        content: Text(
            '“${item.text}”\n\n${accept ? '确认后将加入关注方向。本次操作不会发起联网扫描。' : '这条候选将从待确认列表移除，不会添加关注。'}'),
        actions: [
          TextButton(
              onPressed: () => Navigator.pop(dialog, false),
              child: const Text('取消')),
          FilledButton(
              onPressed: () => Navigator.pop(dialog, true),
              child: Text(accept ? '确认关注' : '确认忽略')),
        ],
      ),
    );
    if (confirmed == true && context.mounted) {
      await model._review(item, accept, snapshot);
    }
  }

  @override
  Widget build(BuildContext context) {
    final snapshot = model.data;
    if (snapshot is! Map ||
        !model._session.active ||
        (!snapshot.containsKey('candidates') &&
            !snapshot.containsKey('candidate_count'))) {
      return const SizedBox.shrink();
    }
    final count = snapshot['candidate_count'], rows = snapshot['candidates'];
    const invalid = Text('关注候选暂不可用，请刷新后核对。');
    if (count is! int || rows is! List || count < rows.length) {
      return invalid;
    }
    if (count == 0) return const SizedBox.shrink();

    // 接口按最新优先返回。总数可能超过当前窗口，不能用数组长度冒充总数。
    final items = <_Candidate>[];
    final ids = <String>{};
    for (final row in rows.take(20)) {
      final item = _Candidate.parse(row);
      if (item == null || !ids.add(item.id)) return invalid;
      items.add(item);
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      const SizedBox(height: 16),
      Text('待确认的关注方向（$count）', style: Theme.of(context).textTheme.titleMedium),
      // 总数包括尚未复核来源的记录，接口可过滤掉失效来源。不可补读私有会话。
      if (items.isEmpty)
        const Text('暂无可核对来源的候选，请稍后刷新。')
      else if (count > items.length)
        Text('当前显示最新可核对的 ${items.length} 条。'),
      for (final item in items)
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child:
                Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(item.text, style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: 4),
              Text('来源会话：${item.source.isEmpty ? '未命名会话' : item.source}'),
              const SizedBox(height: 8),
              Wrap(spacing: 8, children: [
                FilledButton.tonal(
                    onPressed: model.saving
                        ? null
                        : () => _confirm(context, item, true, snapshot),
                    child: const Text('添加关注')),
                TextButton(
                    onPressed: model.saving
                        ? null
                        : () => _confirm(context, item, false, snapshot),
                    child: const Text('忽略')),
              ]),
            ]),
          ),
        ),
      const SizedBox(height: 16),
      Text('我的关注方向', style: Theme.of(context).textTheme.titleMedium),
    ]);
  }
}
