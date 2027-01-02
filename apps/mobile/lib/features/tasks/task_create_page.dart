// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/desktop.dart';
import '../../core/meeting_audio.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
import '../../core/resource.dart';
import '../../core/widgets.dart';
import 'meeting_audio_page.dart';
import 'long_meeting_page.dart';
import 'report_plan.dart';
import 'intelligence_result_model.dart';

/// 仅提交当前用户明确选择的服务器来源引用。标题和来源留在页面内存中，
/// 不传厂商、URL、密钥或自报音频时长；失败不自动重放创建请求。
class TaskCreatePage extends StatefulWidget {
  final Repository repository;
  final bool meeting;
  final bool intelligence;
  final Json? initialAudioSource;
  final List<Json>? initialAudioSources;
  const TaskCreatePage(
      {super.key,
      required this.repository,
      required this.meeting,
      this.intelligence = false,
      this.initialAudioSource,
      this.initialAudioSources});
  @override
  State<TaskCreatePage> createState() => _TaskCreateState();
}

class _TaskCreateState extends State<TaskCreatePage> {
  final title = TextEditingController();
  final outline = TextEditingController();
  late final repository = TaskSessionRepository(widget.repository);
  late final String key = DateTime.now().microsecondsSinceEpoch.toString();
  late final String? token = widget.repository.api.token;
  late final String? identity = widget.repository.api.recordingIdentity;
  late final String endpoint = widget.repository.api.dio.options.baseUrl;
  final List<Json> selected = [];
  bool confirmed = false, saving = false;
  bool submissionUnknown = false;
  String? error;
  bool get report => !widget.meeting && !widget.intelligence;
  ReportPlan get plan => ReportPlan.parse(report ? outline.text : '');
  bool get active =>
      mounted &&
      repository.active &&
      token == widget.repository.api.token &&
      identity == widget.repository.api.recordingIdentity &&
      endpoint == widget.repository.api.dio.options.baseUrl;
  @override
  void initState() {
    super.initState();
    if (widget.meeting && widget.initialAudioSource != null) {
      selected.add(Map<String, dynamic>.from(widget.initialAudioSource!));
    }
    if (widget.meeting && widget.initialAudioSources != null) {
      if (widget.initialAudioSources!.length > 24) {
        error = '会议来源超过 24 段，请返回核对；不会截断后提交。';
        return;
      }
      selected
        ..clear()
        ..addAll(widget.initialAudioSources!
            .map((source) => Map<String, dynamic>.from(source)));
    }
  }

  @override
  void dispose() {
    title.dispose();
    outline.dispose();
    super.dispose();
  }

  Future<void> choose() async {
    final source = await Navigator.push<Json>(
        context,
        MaterialPageRoute(
            builder: (_) => TaskSourcePicker(
                repository: repository, meeting: widget.meeting)));
    if (!active || source == null) return;
    setState(() {
      if (!selected.any((item) => item['id'] == source['id']) &&
          selected.length < (widget.meeting ? 24 : 16)) {
        selected.add(source);
      }
      confirmed = false;
    });
  }

  Future<void> longRecord() async {
    final sources = await Navigator.push<List<Json>>(
        context,
        MaterialPageRoute(
            builder: (_) => LongMeetingPage(repository: widget.repository)));
    if (!active || sources == null || sources.isEmpty) return;
    setState(() {
      selected
        ..clear()
        ..addAll(sources);
      confirmed = false;
    });
  }

  Future<void> record() async {
    final source = await Navigator.push<Json>(
        context,
        MaterialPageRoute(
            builder: (_) => MeetingAudioPage(repository: widget.repository)));
    if (!active || source == null) return;
    setState(() {
      selected
        ..clear()
        ..add(source);
      confirmed = false;
    });
  }

  Future<void> submit() async {
    // 每次提交前重新解析成不可变有序快照。相同请求键绑定这份大纲，
    // 未知回执不能编辑后再次发送，以免已落盘任务与新章节发生幂等冲突。
    final reportPlan = plan;
    if (!active ||
        saving ||
        submissionUnknown ||
        reportPlan.error != null ||
        !confirmed ||
        selected.isEmpty ||
        title.text.trim().isEmpty) {
      return;
    }
    setState(() {
      saving = true;
      error = null;
    });
    try {
      await repository.write(
          'POST',
          widget.intelligence
              ? '/intelligence/scan'
              : widget.meeting
                  ? '/meetings'
                  : '/reports',
          {
            'title': title.text.trim(),
            'request_key': key,
            'confirmed': true,
            if (report && reportPlan.sections.isNotEmpty)
              'report_sections': reportPlan.sections,
            'sources': [
              for (final item in selected)
                {
                  'kind': item['kind'],
                  'id': item['id'],
                  'version': item['version']
                }
            ]
          });
      if (mounted && active) Navigator.pop(context, true);
    } catch (_) {
      if (mounted) {
        setState(() {
          submissionUnknown = report;
          if (report) confirmed = false;
          error = '提交未确认，请返回列表核对；不要重复创建同一任务。';
        });
      }
    } finally {
      if (mounted) setState(() => saving = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
      appBar: AppBar(
          title: Text(widget.intelligence
              ? '创建情报扫描'
              : widget.meeting
                  ? '创建会议任务'
                  : '创建报告任务')),
      body: ListView(padding: const EdgeInsets.all(20), children: [
        if (widget.meeting && kIsWeb)
          Text(
              '${microphoneSupported ? "可在前台录制单段或长会议。" : "浏览器无法安全录音。"}$webMeetingFallback 最多 24 段，按选择顺序转写。')
        else
          Text(widget.meeting && nativeDesktop
              ? '依次选择已上传且就绪的 PCM WAV，最多 24 段，按列表顺序转写。录音与回听请使用手机端。'
              : widget.meeting
                  ? '可录制单段或长会议，在长会议页导入录音自动分段，或依次选择就绪 PCM WAV；最多 24 段，列表顺序就是会议时间线。上传和开始转写需分别确认。'
                  : '选择本人对话中的原始输入，最多 16 条；不会自动读取全部历史。'),
        if (widget.intelligence)
          const Text(
              '按已启用的关注方向分析本次选材；有去重后的新变化才生成站内提醒。本页只分析所选来源，公开关键词与定时扫描请在情报哨兵另行配置。'),
        const Text('真实生成默认关闭。执行前由服务端检查授权、模型和预算；条件未齐备时显示受限，不会产生虚构结果。'),
        const SizedBox(height: 16),
        TextField(
            controller: title,
            maxLength: 100,
            enabled: active && !saving && !submissionUnknown,
            decoration: const InputDecoration(labelText: '任务名称'),
            onChanged: (_) => setState(() => confirmed = false)),
        if (report)
          ExpansionTile(
              title: const Text('分章生成（可选）'),
              subtitle: const Text('留空沿用原单次报告；展开后每行填写一章。'),
              children: [
                TextField(
                    controller: outline,
                    enabled: active && !saving && !submissionUnknown,
                    minLines: 3,
                    maxLines: 8,
                    decoration: InputDecoration(
                        labelText: '章节大纲（可选，每行一章）',
                        helperText: '2–16 章，每章 1–200 字；提交后顺序固定。',
                        errorText: plan.error),
                    onChanged: (_) => setState(() => confirmed = false)),
                if (plan.error == null && plan.sections.isNotEmpty)
                  Text('本次按大纲顺序生成 ${plan.sections.length} 章；修改大纲后需重新确认。'),
              ]),
        OutlinedButton(
            onPressed: saving || submissionUnknown || !active ? null : choose,
            child: const Text('选择来源')),
        if (widget.meeting && !nativeDesktop && audioDraftsSupported)
          OutlinedButton.icon(
              onPressed: saving || submissionUnknown || !active ? null : record,
              icon: const Icon(Icons.mic),
              label: Text(microphoneSupported ? '录音、试听并上传' : '检查会议录音草稿')),
        if (widget.meeting && !nativeDesktop && audioDraftsSupported)
          OutlinedButton.icon(
              onPressed:
                  saving || submissionUnknown || !active ? null : longRecord,
              icon: const Icon(Icons.multitrack_audio),
              label: const Text(kIsWeb ? '长会议分段录音' : '长会议与后台分段录音')),
        for (final item in selected)
          ListTile(
              title: Text('${item['label']}'),
              trailing: IconButton(
                  icon: const Icon(Icons.close),
                  onPressed: saving || submissionUnknown || !active
                      ? null
                      : () => setState(() {
                            selected.remove(item);
                            confirmed = false;
                          }))),
        CheckboxListTile(
            value: confirmed,
            title: const Text('确认将上述来源用于此次任务'),
            subtitle: const Text('启用生成的部署可能向所配置厂商发送来源并产生用量；执行前预留帮豆，未知用量保留待核对。'),
            onChanged: !active ||
                    saving ||
                    submissionUnknown ||
                    plan.error != null ||
                    selected.isEmpty
                ? null
                : (value) => setState(() => confirmed = value == true)),
        if (error != null)
          Text(error!,
              style: TextStyle(color: Theme.of(context).colorScheme.error)),
        FilledButton(
            onPressed: !active ||
                    saving ||
                    submissionUnknown ||
                    plan.error != null ||
                    !confirmed ||
                    selected.isEmpty ||
                    title.text.trim().isEmpty
                ? null
                : submit,
            child: Text(saving ? '正在提交' : '创建任务')),
      ]));
}

/// 分页沿用现有资料接口；不在后台拼接所有会话或全部文件。
class TaskSourcePicker extends StatefulWidget {
  final Repository repository;
  final bool meeting;
  final String? conversationId;
  const TaskSourcePicker(
      {super.key,
      required this.repository,
      required this.meeting,
      this.conversationId});
  @override
  State<TaskSourcePicker> createState() => _TaskSourcePickerState();
}

class _TaskSourcePickerState extends State<TaskSourcePicker> {
  @override
  Widget build(BuildContext context) {
    final path = widget.meeting
        ? '/files'
        : widget.conversationId == null
            ? '/conversations'
            : '/conversations/${widget.conversationId}/messages';
    return DataPage(
        title: '选择任务来源',
        model: ResourceModel(widget.repository, path),
        content: (c, model) {
          final available = rows(model.data)
              .where((item) => widget.meeting
                  ? item['state'] == 'ready' &&
                      item['purpose'] == 'audio' &&
                      '${item['name']}'.toLowerCase().endsWith('.wav')
                  : widget.conversationId == null
                      ? item['status'] == 'active'
                      : item['role'] == 'user' && item['status'] == 'active')
              .toList();
          return Column(children: [
            if (available.isEmpty) const Text('本页没有可用来源，可翻页或返回上传文件、输入对话。'),
            for (final item in available)
              ListTile(
                  title: Text(
                      '${item[widget.meeting ? 'name' : widget.conversationId == null ? 'title' : 'content'] ?? ''}',
                      maxLines: 3,
                      overflow: TextOverflow.ellipsis),
                  onTap: () async {
                    if (!widget.meeting && widget.conversationId == null) {
                      final chosen = await Navigator.push<Json>(
                          c,
                          MaterialPageRoute(
                              builder: (_) => TaskSourcePicker(
                                  repository: widget.repository,
                                  meeting: false,
                                  conversationId: '${item['id']}')));
                      if (c.mounted && chosen != null) Navigator.pop(c, chosen);
                    } else {
                      Navigator.pop(c, <String, dynamic>{
                        'kind': widget.meeting ? 'audio' : 'message',
                        'id': item['id'],
                        'version': widget.meeting ? 1 : item['version'],
                        'label': item[widget.meeting ? 'name' : 'content']
                      });
                    }
                  }),
          ]);
        });
  }
}

/// 只渲染服务器已校验的结构化成果；文本不执行 HTML、模板或来源中的工具指令。
class TaskResultView extends StatelessWidget {
  final dynamic result;
  const TaskResultView({super.key, this.result});
  @override
  Widget build(BuildContext context) {
    if (result is! Map) return const Text('暂无可显示的生成结果');
    final value = result as Map;
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      if (value['schema'] == 'intelligence.v1') ...[
        if (value['judgment'] is Map)
          _IntelligenceJudgmentView(judgment: value['judgment'] as Map),
        if (value['no_update'] == true) const Text('本次没有新的可核验变化'),
        for (final item in value['items'] as List? ?? []) ...[
          SelectableText('${item['summary'] ?? ''}'),
          Text('来源：${(item['source_ids'] as List? ?? []).join('、')}'),
          for (final line in intelligenceFactValueLines(item as Map))
            Text(line),
          for (final line in intelligenceComparisonLines(item['comparison']))
            Text(line),
          const SizedBox(height: 12),
        ],
      ],
      for (final section in value['sections'] as List? ?? []) ...[
        Text('${section['heading']}',
            style: Theme.of(context).textTheme.titleLarge),
        SelectableText('${section['body']}'),
        Text('来源：${(section['source_ids'] as List).join('、')}'),
        const SizedBox(height: 12)
      ],
      if (value['summary'] != null) SelectableText('${value['summary']}'),
      if (value['transcript'] is Map) ...[
        Text('会议转写', style: Theme.of(context).textTheme.titleLarge),
        for (final segment in value['transcript']['segments'] as List? ?? [])
          ListTile(
              title: SelectableText('${segment['content'] ?? ''}'),
              subtitle: Text(
                  '${audioTime(segment['start_ms'] as int? ?? 0)} – ${audioTime(segment['end_ms'] as int? ?? 0)} · ${segment['speaker_label'] ?? '未标注说话人'}')),
      ],
      for (final action in value['action_items'] as List? ?? [])
        ListTile(
            title: Text('${action['text'] ?? action['action'] ?? ''}'),
            subtitle: Text(
                '负责人：${action['owner'] ?? '未明确'} · 截止：${action['due_at'] ?? '未明确'}')),
      for (final source in value['sources'] as List? ?? [])
        ListTile(
            title: Text('来源 ${source['source_id']}：${source['title']}'),
            subtitle: Text('${source['location']} · 版本 ${source['version']}')),
    ]);
  }
}

/// 判断摘要只显示服务端已验权成果中的中文规则、计数及背景标题定位。
/// 背景不是网页证据，不复用来源编号列表；不渲染内部原因码、标识或版本，
/// 也不根据这些引用下载私有正文。旧成果没有 judgment 时保留原展示。
/// 对新增字段逐项检查类型，坏数据只提示待核对，不把缺失计数猜成零。
class _IntelligenceJudgmentView extends StatelessWidget {
  final Map judgment;
  const _IntelligenceJudgmentView({required this.judgment});

  /// 当前背景桥返回固定定位码；翻译成可读位置，绝不直接回显内部路径。
  /// 同时兼容已提供中文位置的服务端；未知机器定位保留待核对提示。
  String _locator(dynamic value) => switch (value) {
        'company:published:steps' => '企业资料 · 已发布经营资料',
        'memory:confirmed:key-value' => '我的记忆 · 已确认经营事实',
        String text when RegExp(r'[\u3400-\u9fff]').hasMatch(text) => text,
        _ => '待核对',
      };

  @override
  Widget build(BuildContext context) {
    final model = IntelligenceJudgmentModel.fromJson(judgment);
    final sources = judgment['context_sources'];
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text('变化判断规则：${model.ruleLabel}'),
      Text('采纳数量：${model.acceptedLabel}'),
      Text('抑制数量：${model.suppressedLabel}'),
      for (final line in model.baselineLines) Text(line),
      for (final line in model.suppressionLines) Text(line),
      if (model.isBaseline)
        const Text('首次有效采样仅建基线，不提醒；同一主体、指标、期间、单位和站点，'
            '后续有更新发布时间且值变化时才提醒。不同期间或单位各建基线；'
            '用量未经可靠核验时不推进。仅按可定位引文中的事实值比较，'
            '不代表语义理解或真实判断质量已验证。'),
      if (sources is List)
        for (final source in sources)
          if (source is Map &&
              source['title'] is String &&
              (source['title'] as String).trim().isNotEmpty)
            ListTile(
                title: Text('判断背景：${source['title']}'),
                subtitle: Text('定位：${_locator(source['locator'])}')),
      const SizedBox(height: 12),
    ]);
  }
}
