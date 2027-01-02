// SDK 3.50 的迁移提示不影响标准 Material 兼容入口；保持官方 Flutter API。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart' show kIsWeb;

import '../../core/resource.dart';
import '../../core/desktop.dart';
import '../../core/app_theme.dart';
import 'phone_decision.dart';
import 'decision_desk.dart';
import '../desktop/desktop_workspace.dart';
import '../../core/widgets.dart';
import 'share_page.dart';
import 'chat_run_model.dart';
import 'chat_sources.dart';
import 'chat_sources_dialog.dart';
import '../knowledge/knowledge_page.dart';
import '../capability_admin/capability_skill_model.dart';
import '../tasks/task_usage_page.dart';
import '../matters/matter_card.dart';
import '../matters/matters_page.dart';
import '../actions/actions_page.dart';
import '../metrics/metrics_page.dart';
import '../dashboard/dashboard_page.dart';
import '../dashboard/dashboard_entry.dart';
import 'voice_input_page.dart';

class DecisionPage extends StatefulWidget {
  final Repository repository;
  final VoidCallback attachments;
  final bool canManageCompanyKnowledge;
  final bool admin;
  const DecisionPage({
    super.key,
    required this.repository,
    required this.attachments,
    this.canManageCompanyKnowledge = false,
    this.admin = false,
  });
  @override
  State<DecisionPage> createState() => _DecisionState();
}

class _DecisionState extends State<DecisionPage> {
  static const templates = [
    '帮我梳理企业目前的经营挑战',
    '如何找到适合产品的目标客户？',
    '帮我制定未来三个月的行动计划',
  ];
  void knowledge() => Navigator.push(
      context,
      MaterialPageRoute<void>(
          builder: (_) => KnowledgePage(
              repository: widget.repository,
              canManageCompany: widget.canManageCompanyKnowledge)));
  void history() => Navigator.push(
      context,
      MaterialPageRoute<void>(
          builder: (_) => ConversationList(repository: widget.repository)));
  Future<void> start() async {
    if (input.text.trim().isEmpty) {
      inform(context, '请先填写问题');
      return;
    }
    await openConversation(context, widget.repository,
        initial: input.text.trim());
  }

  final input = TextEditingController();
  @override
  void dispose() {
    // 该入口属于登录 Shell；退出登录或销毁入口时清除会话私有草稿。
    // 普通对话返回仅销毁 ConversationPage，不影响同一登录内的幂等重试。
    ChatRunModel.clearPending(widget.repository);
    input.dispose();
    super.dispose();
  }

  /// 短语音仅追加到当前草稿。跨页面返回后复核原来的令牌和端点，
  /// 防止换号后拼接旧内容；超长时保留已有输入，不自动开启会话。
  Future<void> appendVoice() async {
    final token = widget.repository.api.token;
    final endpoint = widget.repository.api.dio.options.baseUrl;
    final text = await Navigator.push<String>(
        context,
        MaterialPageRoute(
            builder: (_) => VoiceInputPage(repository: widget.repository)));
    if (!mounted ||
        text == null ||
        widget.repository.api.token != token ||
        widget.repository.api.dio.options.baseUrl != endpoint) {
      return;
    }
    final value = input.text.trim().isEmpty ? text : '${input.text}\n$text';
    if (value.length > 20000) {
      if (context.mounted) {
        inform(context, '合并后文字超过两万字，请先精简已有问题。');
      }
      return;
    }
    input.text = value;
  }

  @override
  Widget build(BuildContext context) {
    // 企业角色只决定入口，独立于知识库编辑权限。点击时才冻结本次会话。
    final VoidCallback? metrics = widget.admin
        ? () => openMetrics(context, widget.repository, admin: widget.admin)
        : null;
    final VoidCallback? dashboard = widget.admin
        ? () => openDashboard(context, widget.repository, admin: widget.admin)
        : null;
    if (phoneHost) {
      return PhoneDecision(
        dashboard: dashboard,
        metrics: metrics,
        actionCenter: () => openActions(context, widget.repository),
        matters: () => openMatters(context, widget.repository),
        input: input,
        templates: templates,
        attachments: widget.attachments,
        voice: appendVoice,
        history: history,
        knowledge: knowledge,
        start: start,
        create: () => openConversation(context, widget.repository),
      );
    }
    final browser = DesktopScope.of(context)?.browser == true;
    return (nativeDesktop || browser) &&
            MediaQuery.sizeOf(context).width >= workspaceSidebarWidth
        ? DecisionDesk(
            voice: browser ? appendVoice : null,
            dashboard: dashboard,
            metrics: metrics,
            repository: widget.repository,
            input: input,
            templates: templates,
            attachments: widget.attachments,
            history: history,
            knowledge: knowledge,
            start: start,
            create: () => openConversation(context, widget.repository))
        : Scaffold(
            appBar: AppBar(
              title: const Text('企小帮 · 决策'),
              actions: [
                IconButton(
                  tooltip: '知识库',
                  onPressed: knowledge,
                  icon: const Icon(Icons.library_books_outlined),
                ),
                TextButton(
                  onPressed: history,
                  child: const Text('历史'),
                ),
                IconButton(
                  tooltip: '新对话',
                  onPressed: () => openConversation(context, widget.repository),
                  icon: const Icon(Icons.add_comment_outlined),
                ),
              ],
            ),
            body: ListView(
              padding: const EdgeInsets.all(20),
              children: [
                if (dashboard != null) DashboardEntry(dashboard),
                const Card(
                  color: Color(0xff24272d),
                  child: Padding(
                    padding: EdgeInsets.all(24),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '让经营问题，更清晰',
                          style: TextStyle(
                            color: Colors.white,
                            fontFamily: 'QxbSerif',
                            fontFamilyFallback: ['QxbSans', 'sans-serif'],
                            fontSize: 26,
                            fontWeight: FontWeight.bold,
                          ),
                        ),
                        SizedBox(height: 16),
                        Text(
                          '结合企业资料，梳理问题与行动方向',
                          style: TextStyle(color: Color(0xffd7bb7b)),
                        ),
                      ],
                    ),
                  ),
                ),
                const SizedBox(height: 24),
                Wrap(
                  alignment: WrapAlignment.spaceBetween,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    const Text('从一个问题开始', style: TextStyle(fontSize: 22)),
                    TextButton(
                      onPressed: () => openMatters(context, widget.repository),
                      child: const Text('经营事项'),
                    ),
                    TextButton(
                      onPressed: () => openActions(context, widget.repository),
                      child: const Text('行动中心'),
                    ),
                    if (metrics != null)
                      TextButton(onPressed: metrics, child: const Text('经营指标')),
                  ],
                ),
                for (final template in templates)
                  Card(
                    child: ListTile(
                      title: Text(template),
                      trailing: const Icon(Icons.north_west),
                      onTap: () => input.text = template,
                    ),
                  ),
                const SizedBox(height: 24),
                TextField(
                  controller: input,
                  maxLines: 5,
                  decoration: const InputDecoration(hintText: '描述你的经营问题…'),
                ),
                Row(
                  children: [
                    IconButton(
                      tooltip: '附件',
                      onPressed: widget.attachments,
                      icon: const Icon(Icons.attach_file),
                    ),
                    if (!nativeDesktop)
                      IconButton(
                        tooltip: '短语音输入',
                        onPressed: appendVoice,
                        icon: const Icon(Icons.mic_none),
                      ),
                    const Spacer(),
                    FilledButton(
                      onPressed: start,
                      child: const Text('进入对话'),
                    ),
                  ],
                ),
                const Text('模板仅填入输入框。发送后可手动刷新查看回答生成进度。'),
              ],
            ),
          );
  }
}

Future<void> openConversation(
  BuildContext context,
  Repository r, {
  String initial = '',
}) async {
  try {
    final data = await r.write('POST', '/conversations', {
      'title': initial.isEmpty
          ? '新对话'
          : initial.substring(0, initial.length > 40 ? 40 : initial.length),
    });
    if (context.mounted) {
      await Navigator.push(
        context,
        MaterialPageRoute<void>(
          builder: (_) => ConversationPage(
            repository: r,
            id: '${data['id']}',
            initial: initial,
          ),
        ),
      );
    }
  } catch (e) {
    if (context.mounted) inform(context, '$e');
  }
}

class ConversationList extends StatelessWidget {
  final Repository repository;
  const ConversationList({super.key, required this.repository});
  @override
  Widget build(BuildContext context) => DataPage(
        title: '历史对话',
        model: ResourceModel(repository, '/conversations'),
        content: (c, m) => Column(
          children: [
            if (rows(m.data).isEmpty) const Text('还没有对话，返回决策页创建一个'),
            for (final row in rows(m.data))
              ListTile(
                title: Text('${row['title']}'),
                subtitle: Text('${row['updated_at'] ?? ''}'),
                onTap: () => Navigator.push(
                  c,
                  MaterialPageRoute<void>(
                    builder: (_) => ConversationPage(
                      repository: repository,
                      id: '${row['id']}',
                    ),
                  ),
                ),
                trailing: PopupMenuButton<String>(
                  onSelected: (action) async {
                    try {
                      if (action == 'delete') {
                        if (!await confirm(c, '删除对话', '删除后不可恢复，相关分享可能失效。')) {
                          return;
                        }
                        await m.mutate(
                          'DELETE',
                          '/conversations/${row['id']}?version=${row['version']}',
                          {},
                        );
                        await m.load();
                      } else if (c.mounted) {
                        await Navigator.push(
                          c,
                          MaterialPageRoute<bool>(
                            builder: (_) => FieldsPage(
                              title: '重命名',
                              fields: const {'title': '标题'},
                              initial: row,
                              submit: (v) async {
                                await m.mutate(
                                  'PATCH',
                                  '/conversations/${row['id']}',
                                  {...v, 'version': row['version']},
                                );
                              },
                            ),
                          ),
                        );
                        await m.load();
                      }
                    } catch (e) {
                      if (c.mounted) inform(c, '$e');
                    }
                  },
                  itemBuilder: (_) => const [
                    PopupMenuItem(value: 'rename', child: Text('重命名')),
                    PopupMenuItem(value: 'delete', child: Text('删除')),
                  ],
                ),
              ),
          ],
        ),
      );
}

class ConversationPage extends StatefulWidget {
  final Repository repository;
  final String id, initial;
  const ConversationPage({
    super.key,
    required this.repository,
    required this.id,
    this.initial = '',
  });
  @override
  State<ConversationPage> createState() => _ConversationState();
}

class _ConversationState extends State<ConversationPage> {
  late final input = TextEditingController(text: widget.initial);
  late final ChatRunModel runs = ChatRunModel(widget.repository, widget.id);
  late final CapabilitySkillModel skills =
      CapabilitySkillModel(widget.repository);
  late final ResourceModel messages =
      ResourceModel(widget.repository, '/conversations/${widget.id}/messages');
  bool useKnowledge = false;
  // 仅当前页面的单次许可，不加载档案/记忆正文，不写入本地草稿。
  // 离开页面后选择销毁；未确认发送则由模型保存不可变幂等意图。
  bool useCompanyProfile = false, useMemories = false, semanticMemories = false;
  String skillId = 'general';
  ConfirmedChatSources? sources;
  @override
  void initState() {
    super.initState();
    runs.recover();
    runs.loadSourceSettings();
    runs.loadCapabilities();
    skills.load();
  }

  Future<void> _chooseSources() async {
    if (!runs.canSend || !runs.sourceSettings.available) return;
    final confirmed = await showDialog<ConfirmedChatSources>(
      context: context,
      builder: (_) => ChatSourcesDialog(model: runs, initial: sources),
    );
    if (!mounted ||
        confirmed == null ||
        !runs.canSend ||
        !runs.sourceSettings.allows(confirmed)) {
      return;
    }
    setState(() => sources = confirmed);
  }

  void _clearAcceptedDraft() {
    input.clear();
    setState(() {
      useKnowledge = false;
      useCompanyProfile = false;
      useMemories = false;
      semanticMemories = false;
      sources = null;
    });
  }

  /// 普通回答来自历史消息；含企业资料的回答只在带来源校验的任务卡中展示，
  /// 不能混入旧消息或匿名分享。普通回答完成后定位消息末页。
  /// 每次异步读取前复核页面和登录作用域；不启动计时器或任何补偿 POST。
  Future<void> _reloadMessages() async {
    if (!mounted || !runs.sessionActive) return;
    await messages.load();
    if (!mounted || !runs.sessionActive || messages.error != null) return;
    final data = messages.data;
    if (runs.runs.any((run) => run.status == 'completed') && data is Map) {
      final total = data['total'];
      if (total is int && total > 0) {
        final lastPage = (total + messages.pageSize - 1) ~/ messages.pageSize;
        if (lastPage != messages.currentPage) {
          await messages.load(filter: {'page': lastPage});
        }
      }
    }
  }

  // 分享仍可选普通回答。事项只接受本人消息，跨页只记编号和当时的版本，
  // 混选时明确提示，避免静默漏选或把助手回答当作事实。
  final selected = <String, MatterSource?>{};
  void _createMatter() {
    if (!runs.sessionActive) return;
    if (selected.length > 12 || selected.containsValue(null)) {
      inform(context, '请只选择本人发送且有版本的消息，最多 12 条');
      return;
    }
    createMatter(context, widget.repository,
        selected.values.cast<MatterSource>().toList());
  }

  @override
  void dispose() {
    runs.dispose();
    skills.dispose();
    input.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: runs,
        builder: (_, __) => DataPage(
          title: '对话',
          model: messages,
          content: (c, m) => Column(
            children: [
              for (final row in rows(m.data))
                Card(
                  child: ListTile(
                    title: Text('${row['content']}'),
                    subtitle: Text('${row['role'] ?? ''}'),
                    leading: Checkbox(
                        value: selected.containsKey('${row['id']}'),
                        onChanged: (value) => setState(() {
                              if (value == true) {
                                selected['${row['id']}'] =
                                    messageReference(row);
                              } else {
                                selected.remove('${row['id']}');
                              }
                            })),
                    onLongPress: () => setState(() {
                      selected['${row['id']}'] = messageReference(row);
                    }),
                  ),
                ),
              Text('已选 ${selected.length} 条消息（翻页保留选择）'),
              Wrap(children: [
                TextButton(
                    onPressed: selected.isEmpty
                        ? null
                        : () => setState(selected.clear),
                    child: const Text('清除选择')),
                FilledButton(
                    onPressed: selected.isEmpty
                        ? null
                        : () => Navigator.push(
                            c,
                            MaterialPageRoute<void>(
                                builder: (_) => SharePage(
                                    repository: widget.repository,
                                    conversationId: widget.id,
                                    messageIds: selected.keys.toList()))),
                    child: const Text('预览所选消息')),
                if (selected.isNotEmpty)
                  TextButton(
                      onPressed: _createMatter, child: const Text('转为经营事项')),
                if (selected.length == 1 && selected.values.single != null)
                  TextButton(
                    onPressed: () {
                      if (runs.sessionActive) {
                        openMatters(context, widget.repository,
                            source: selected.values.single);
                      }
                    },
                    child: const Text('查看关联事项'),
                  ),
              ]),
              TextField(
                controller: input,
                maxLines: 4,
                decoration: const InputDecoration(labelText: '消息正文'),
              ),
              const SizedBox(height: 12),
              ListenableBuilder(
                  listenable: skills,
                  builder: (_, __) => Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          DropdownButtonFormField<String>(
                            // 初始值不是受控值。目录变化后重建字段，保留用户选择或明确显示失效项，
                            // 不能把已停用的企业技能静默替换成通用决策后发送。
                            key: ValueKey(
                                'skill:$skillId:${skills.loading}:${skills.allows(skillId)}'),
                            initialValue: skillId,
                            isExpanded: true,
                            decoration:
                                const InputDecoration(labelText: '分析方式'),
                            items: [
                              for (final entry
                                  in CapabilitySkillModel.builtins.entries)
                                DropdownMenuItem(
                                    value: entry.key, child: Text(entry.value)),
                              for (final item in skills.items)
                                DropdownMenuItem(
                                    value: skills.id(item),
                                    child: Text(
                                        '${item.title} · 企业 v${item.selectedRevision}',
                                        overflow: TextOverflow.ellipsis)),
                              if (!skills.allows(skillId))
                                DropdownMenuItem(
                                    value: skillId,
                                    enabled: false,
                                    child: const Text('所选企业技能待重新确认',
                                        overflow: TextOverflow.ellipsis)),
                            ],
                            onChanged: runs.busy || runs.hasPending
                                ? null
                                : (value) => setState(
                                    () => skillId = value ?? 'general'),
                          ),
                          if (skills.loading)
                            const Text('正在读取企业技能；内置分析方式仍可使用。'),
                          if (skills.error != null) Text(skills.error!),
                          if (!skills.allows(skillId))
                            const Text(
                                '所选技能可能已停用、版本已切换或授权已变化。请刷新技能目录并重新选择后再发送。'),
                          const Text(
                              '企业技能由本人主动选择；平台发布不会自动切换企业固定版本。技能停用时请刷新目录并重新选择。'),
                          Wrap(spacing: 8, children: [
                            TextButton(
                                onPressed: skills.loading ||
                                        runs.busy ||
                                        runs.hasPending
                                    ? null
                                    : () => skills.load(),
                                child: const Text('刷新技能目录')),
                            if (skills.hasMore)
                              TextButton(
                                  onPressed: skills.loading ||
                                          runs.busy ||
                                          runs.hasPending
                                      ? null
                                      : () => skills.load(more: true),
                                  child: const Text('加载更多企业技能')),
                          ]),
                        ],
                      )),
              CheckboxListTile(
                title: const Text('本次参考知识库'),
                subtitle: const Text('查找与问题相关的已授权资料，并可将摘录发送给已配置的模型。'),
                value: useKnowledge,
                onChanged: runs.busy || runs.hasPending
                    ? null
                    : (value) => setState(() => useKnowledge = value ?? false),
              ),
              CheckboxListTile(
                title: const Text('本次参考已发布企业档案'),
                value: useCompanyProfile,
                onChanged: !runs.canSend
                    ? null
                    : (value) =>
                        setState(() => useCompanyProfile = value ?? false),
              ),
              CheckboxListTile(
                title: const Text('本次参考已确认记忆'),
                value: useMemories,
                onChanged: !runs.canSend
                    ? null
                    : (value) => setState(() {
                          useMemories = value ?? false;
                          if (!useMemories) semanticMemories = false;
                        }),
              ),
              if (runs.semanticAvailable)
                CheckboxListTile(
                  title: const Text('本次使用远端语义检索'),
                  subtitle: const Text(
                      '可检索较早的记忆。本次会把问题和最多 24 条本人已确认记忆摘录发给平台配置的向量或重排服务，'
                      '可能消耗帮豆。未建索引的记忆会分批补充，单次可能找不全。不会用于公开搜索。'),
                  value: semanticMemories,
                  onChanged: !runs.canSend || !useMemories
                      ? null
                      : (value) =>
                          setState(() => semanticMemories = value ?? false),
                ),
              const Text('所选档案和记忆会发给当前已配置决策模型，不把内容用于公开搜索。'
                  '未确认、停用或过期的内容不会使用；自动记录开关与本次召回独立。'),
              if (runs.sourceSettings.available && !runs.hasPending) ...[
                TextButton.icon(
                  onPressed: runs.canSend ? _chooseSources : null,
                  icon: const Icon(Icons.add_link),
                  label: Text(sources == null ? '添加外部资料' : '编辑已确认的外部资料'),
                ),
                if (sources case final confirmed?) ...[
                  if (confirmed.publicQuery case final query?)
                    Text('已确认公开关键词：$query'),
                  if (confirmed.readWeb) const Text('已确认读取搜索命中的公开网页'),
                  if (confirmed.document case final document?)
                    Text('已确认 PDF：${document.name}'),
                  TextButton(
                    onPressed: runs.canSend
                        ? () => setState(() => sources = null)
                        : null,
                    child: const Text('移除外部资料'),
                  ),
                ],
              ],
              if (runs.error != null) Text(runs.error!),
              if (runs.hasPending) ...[
                const Text('上次发送尚未确认；新消息暂缓发送。'),
                TextButton(
                  onPressed: runs.busy
                      ? null
                      : () async {
                          final accepted = await runs.retrySend();
                          if (!mounted) return;
                          if (accepted) _clearAcceptedDraft();
                          await _reloadMessages();
                        },
                  child: const Text('用同一请求编号重试发送'),
                ),
              ],
              FilledButton(
                onPressed: !runs.canSend
                    ? null
                    : () async {
                        if (!skills.allows(skillId)) {
                          inform(context, '所选企业技能已失效或尚未确认，请刷新目录并重新选择。');
                          return;
                        }
                        final accepted = await runs.send(input.text,
                            useKnowledge: useKnowledge,
                            useCompanyProfile: useCompanyProfile,
                            useMemories: useMemories,
                            semanticMemories: semanticMemories,
                            skillId: skillId,
                            sources: sources);
                        if (!mounted) return;
                        if (accepted) _clearAcceptedDraft();
                        await _reloadMessages();
                      },
                child: Text(runs.busy ? '处理中…' : '发送问题'),
              ),
              TextButton(
                onPressed: runs.busy
                    ? null
                    : () async {
                        await runs.recover();
                        if (mounted) await _reloadMessages();
                      },
                child: const Text('刷新消息和任务'),
              ),
              for (final run in runs.runs)
                Card(
                    child: Column(children: [
                  Text(run.label),
                  if (run.errorCode?.startsWith('capability_') == true ||
                      run.errorCode == 'execution_preflight_failed')
                    const Text('如所选企业技能已停用或授权变化，请刷新技能目录并重新选择；不会自动重新生成。'),
                  if (run.reason != null) Text(run.reason!),
                  for (final label
                      in run.sourceStatus?.labels ?? const <String>[])
                    Text(label),
                  if (run.answer != null &&
                      (run.evidence.isNotEmpty || runs.streamingAvailable)) ...[
                    if (run.status == 'running')
                      const Text('临时回答 · 尚未完成，不支持分享'),
                    // Web 的只读编辑框在未聚焦时不向辅助技术提供正文。
                    // 直接发布当前累积文本作为独立节点，同时保留选取和复制。
                    if (kIsWeb)
                      Semantics(
                        container: true,
                        child: SelectionArea(child: Text(run.answer!)),
                      )
                    else
                      SelectableText(run.answer!),
                    if (run.evidence.isNotEmpty) const Text('本次参考资料'),
                    for (final source in run.evidence)
                      Text(chatEvidenceLabel(source)),
                  ],
                  Text('任务编号：${run.id}'),
                  TextButton(
                    onPressed: () => Navigator.push(
                        context,
                        MaterialPageRoute<void>(
                            builder: (_) => TaskUsagePage.semantic(
                                repository: widget.repository, runId: run.id))),
                    child: const Text('查看记忆检索用量'),
                  ),
                  if (runs.streamingAvailable &&
                      {'queued', 'running', 'stopping'}.contains(run.status))
                    TextButton(
                        onPressed: () => runs.follow(run),
                        child: const Text('继续接收')),
                  TextButton(
                    onPressed: runs.busy
                        ? null
                        : () async {
                            await runs.refresh(run);
                            if (mounted) await _reloadMessages();
                          },
                    child: const Text('刷新此任务'),
                  ),
                  if (run.canCancel)
                    TextButton(
                      onPressed: runs.busy ? null : () => runs.cancel(run),
                      child: Text(run.status == 'running' ? '停止接收' : '取消任务'),
                    ),
                ])),
              const Text('刷新和继续接收只查询同一任务，不会重新生成。停止接收不代表供应商未计费。'),
            ],
          ),
        ),
      );
}
