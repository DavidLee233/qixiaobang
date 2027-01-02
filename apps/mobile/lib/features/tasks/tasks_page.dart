// SDK 3.50 的迁移提示不影响标准 Material 兼容入口；保持官方 Flutter API。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import '../../core/resource.dart';
import '../../core/desktop.dart';
import '../../core/meeting_audio.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
import '../../core/app_theme.dart';
import '../../core/phone_list_page.dart';
import '../../core/phone_ui.dart';
import 'phone_tasks.dart';
import '../../core/widgets.dart';
import 'task_create_page.dart';
import 'task_usage_page.dart';
import 'meeting_audio_page.dart';
import 'long_meeting_page.dart';
import 'meeting_lifecycle_widget.dart';
import 'report_delivery_page.dart';
import 'report_delivery_repository.dart';
import 'report_archive_page.dart';
import 'report_archive_repository.dart';
import '../../core/api.dart';
import 'report_plan.dart';
import 'intelligence_result_model.dart';

class TasksPage extends StatefulWidget {
  final Repository repository;
  final String kind;
  const TasksPage({super.key, required this.repository, required this.kind});
  @override
  State<TasksPage> createState() => _TasksState();
}

class _TasksState extends State<TasksPage> {
  late final repository = TaskSessionRepository(widget.repository);
  String status = '';
  int audioCount(dynamic data) {
    final count = data is Map ? data['audio_segment_count'] : null;
    return count is int && count >= 1 && count <= 24 ? count : 1;
  }

  /// 报告只在整份成功后交付正文。通用 Details 同样排除 result，防止
  /// 将分章检查点或旧执行正文当作当前成果显示；进度由专用中文 UI 呈现。
  dynamic reportMetadata(dynamic data) => data is Map
      ? {
          for (final entry in data.entries)
            if (!['result', 'report_progress'].contains(entry.key))
              entry.key: entry.value
        }
      : data;

  Widget progress(dynamic data) {
    final label = reportProgressLabel(data);
    return label == null ? const SizedBox.shrink() : Text(label);
  }

  /// 详情所见宿主行版本冻结到归档页。未完成/无真实执行成果时仍可看
  /// 已有历史，但不提供当前归档按钮；最终有效性由预览和归档接口重验。
  void openArchive(BuildContext context, String reportId, dynamic task,
      {bool previewCurrent = false}) {
    if (!repository.active) return;
    final currentVersion = reportResultAvailable(task) &&
            task is Map &&
            task['execution_version'] != null &&
            task['version'] is int
        ? task['version'] as int
        : null;
    final archive = ReportArchiveRepository(repository.api, reportId,
        currentVersion: currentVersion);
    Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => ReportArchivePage(
                repository: archive, previewCurrent: previewCurrent)));
  }

  @override
  Widget build(BuildContext context) {
    final meeting = widget.kind == 'meetings';
    final intelligence = widget.kind == 'intelligence';
    final phone = phoneHost && !intelligence;
    const filters = {
      '': '全部',
      'queued': '待执行',
      'running': '执行中',
      'succeeded': '已完成',
      'failed': '失败',
      'blocked': '受限'
    };

    // 保留录音页返回后的原始来源对象，只有用户在创建页确认后才会提交任务。
    Future<void> record(BuildContext c, ResourceModel m) async {
      final source = await Navigator.push<Json>(
          c,
          MaterialPageRoute(
              builder: (_) => MeetingAudioPage(repository: widget.repository)));
      if (!c.mounted || source == null) return;
      await Navigator.push(
          c,
          MaterialPageRoute<bool>(
              builder: (_) => TaskCreatePage(
                  repository: widget.repository,
                  meeting: true,
                  initialAudioSource: source)));
      await m.load();
    }

    Future<void> recordLong(BuildContext c, ResourceModel m) async {
      final sources = await Navigator.push<List<Json>>(
          c,
          MaterialPageRoute(
              builder: (_) => LongMeetingPage(repository: widget.repository)));
      if (!c.mounted || sources == null) return;
      await Navigator.push(
          c,
          MaterialPageRoute<bool>(
              builder: (_) => TaskCreatePage(
                  repository: widget.repository,
                  meeting: true,
                  initialAudioSources: sources)));
      await m.load();
    }

    Future<void> create(BuildContext c, ResourceModel m) async {
      await Navigator.push(
          c,
          MaterialPageRoute<bool>(
              builder: (_) => TaskCreatePage(
                  repository: repository,
                  meeting: meeting,
                  intelligence: intelligence)));
      await m.load();
    }

    void select(ResourceModel m, String value) {
      setState(() => status = value);
      m.load(filter: {'status': status});
    }

    Widget taskRow(Json row, {required VoidCallback onTap}) {
      if (phone) {
        final status = row['status'];
        return PhoneTaskRow(
          title: '${row['title']}',
          statusLabel:
              filters[status] ?? (status == 'cancelled' ? '已取消' : '状态待核对'),
          tone: switch (status) {
            'succeeded' => PhoneTone.positive,
            'failed' => PhoneTone.failure,
            'blocked' || 'running' => PhoneTone.attention,
            _ => PhoneTone.neutral,
          },
          reason: row['reason']?.toString(),
          progress: meeting ? null : reportProgressLabel(row),
          open: onTap,
        );
      }
      return Card(
        child: ListTile(
          title: Text('${row['title']}'),
          subtitle: !meeting &&
                  !intelligence &&
                  reportProgressLabel(row) != null
              ? Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text('${row['status']} · ${row['reason'] ?? ''}'),
                  progress(row),
                ])
              : Text(intelligence
                  ? intelligenceTaskStatus(row['status'])
                  : '${row['status']} · ${row['reason'] ?? ''}'),
          onTap: onTap,
        ),
      );
    }

    return mainListPage(
        usePhoneLayout: phone,
        title: intelligence
            ? '情报扫描记录'
            : meeting
                ? '会议'
                : '报告',
        model: ResourceModel(repository,
            intelligence ? '/intelligence/tasks' : '/${widget.kind}'),
        content: (c, m) => !repository.active
            ? const Text('账号或服务地址已变化，请重新打开任务页面。')
            : Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                if (meeting && nativeDesktop)
                  const ListTile(
                    leading: Icon(Icons.graphic_eq),
                    title: Text('会议音频与纪要'),
                    subtitle:
                        Text('在「我的」上传 PCM WAV 文件，创建任务时按会议顺序选择音频。录音与回听请使用手机端。'),
                  ),
                if (meeting && !microphoneSupported)
                  const Text('浏览器无法安全录音。$webMeetingFallback'),
                if (meeting && !playbackSupported)
                  const Text('当前浏览器不支持 WAV 回听，可使用手机端。'),
                if (meeting && phone) ...[
                  PhoneMeetingBanner(
                    record: () => record(c, m),
                    recordLong: () => recordLong(c, m),
                  ),
                  const SizedBox(height: 20),
                ] else if (meeting && !nativeDesktop && audioDraftsSupported)
                  Card(
                      color: const Color(0xff24272d),
                      child: Padding(
                          padding: const EdgeInsets.all(20),
                          child: Column(children: [
                            const Text('会议音频与纪要',
                                style: TextStyle(
                                    color: Colors.white, fontSize: 22)),
                            TextButton.icon(
                                style: TextButton.styleFrom(
                                    foregroundColor: const Color(0xffe7d6b1)),
                                onPressed: () => record(c, m),
                                icon: const Icon(Icons.mic),
                                label: Text(microphoneSupported
                                    ? '录制会议音频'
                                    : '检查会议录音草稿')),
                            TextButton.icon(
                                style: TextButton.styleFrom(
                                    foregroundColor: const Color(0xffe7d6b1)),
                                onPressed: () => recordLong(c, m),
                                icon: const Icon(Icons.multitrack_audio),
                                label: const Text(
                                    kIsWeb ? '长会议分段录音' : '长会议与后台分段录音')),
                          ]))),
                if (phone)
                  PhoneTaskFilters(
                    count:
                        '筛选总数：${m.data is Map ? m.data['total'] ?? '未提供' : '未提供'}',
                    status: status,
                    filters: filters,
                    select: (value) => select(m, value),
                    create: () => create(c, m),
                  )
                else ...[
                  Text(
                      '筛选总数：${m.data is Map ? m.data['total'] ?? '未提供' : '未提供'}',
                      style: const TextStyle(fontSize: 24)),
                  Wrap(spacing: 8, children: [
                    for (final entry in filters.entries)
                      ChoiceChip(
                        label: Text(entry.value),
                        selected: status == entry.key,
                        onSelected: (_) => select(m, entry.key),
                      )
                  ]),
                  FilledButton(
                      onPressed: () => create(c, m),
                      child: Text(intelligence ? '选择来源并扫描' : '创建任务')),
                ],
                if (rows(m.data).isEmpty)
                  if (phone)
                    PhoneEmpty(
                        meeting ? Icons.mic_none : Icons.description_outlined,
                        '暂无任务，可刷新或创建任务')
                  else
                    const Padding(
                        padding: EdgeInsets.all(32),
                        child: Text('暂无任务，可刷新或创建任务')),
                for (final row in rows(m.data))
                  taskRow(row,
                      onTap: () => Navigator.push(
                          c,
                          MaterialPageRoute<void>(
                              builder: (_) => DataPage(
                                  title: '任务详情',
                                  model: ResourceModel(
                                      repository, '/tasks/${row['id']}'),
                                  content: (c, detail) => !repository.active
                                      ? const Text('账号或服务地址已变化，请重新打开任务页面。')
                                      : Column(children: [
                                          if (!meeting && !intelligence)
                                            progress(detail.data),
                                          Details(intelligence
                                              ? intelligenceTaskMetadata(
                                                  detail.data)
                                              : !meeting
                                                  ? reportMetadata(detail.data)
                                                  : detail.data),
                                          TaskResultView(
                                              result: detail.data is Map &&
                                                      (meeting ||
                                                          intelligence ||
                                                          reportResultAvailable(
                                                              detail.data))
                                                  ? detail.data['result']
                                                  : null),
                                          if (meeting &&
                                              !nativeDesktop &&
                                              playbackSupported)
                                            for (var segment = 0;
                                                segment <
                                                    audioCount(detail.data);
                                                segment++)
                                              TextButton.icon(
                                                  onPressed: () => Navigator.push(
                                                      c,
                                                      MaterialPageRoute<void>(
                                                          builder: (_) => MeetingAudioPage(
                                                              repository: widget
                                                                  .repository,
                                                              taskId:
                                                                  '${row['id']}',
                                                              segmentIndex:
                                                                  segment))),
                                                  icon: const Icon(
                                                      Icons.headphones),
                                                  label: Text(audioCount(
                                                              detail.data) ==
                                                          1
                                                      ? '回听会议原音'
                                                      : '回听会议原音 · 分段 ${segment + 1}')),
                                          TextButton(
                                              onPressed: () => Navigator.push(
                                                  c,
                                                  MaterialPageRoute<void>(
                                                      builder: (_) =>
                                                          TaskUsagePage(
                                                              repository:
                                                                  repository,
                                                              taskId: row['id']
                                                                  as String))),
                                              child: const Text('查看阶段用量')),
                                          TextButton(
                                              onPressed: detail.saving ||
                                                      (detail.data is Map &&
                                                          detail.data[
                                                                  'retry_allowed'] ==
                                                              false)
                                                  ? null
                                                  : () async {
                                                      try {
                                                        await detail.mutate(
                                                            'POST',
                                                            '/tasks/${row['id']}/retry',
                                                            {
                                                              'version': (detail
                                                                          .data
                                                                      as Map)[
                                                                  'version']
                                                            });
                                                        await detail.load();
                                                      } catch (e) {
                                                        if (c.mounted) {
                                                          inform(c, '$e');
                                                        }
                                                      }
                                                    },
                                              child: const Text('请求重试')),
                                          if (detail.data is Map &&
                                              [
                                                'blocked',
                                                'queued',
                                                'running'
                                              ].contains(detail.data['status']))
                                            TextButton(
                                                onPressed: detail.saving
                                                    ? null
                                                    : () async {
                                                        try {
                                                          await detail.mutate(
                                                              'POST',
                                                              '/tasks/${row['id']}/cancel',
                                                              {
                                                                'version': detail
                                                                        .data[
                                                                    'version']
                                                              });
                                                          await detail.load();
                                                        } catch (e) {
                                                          if (c.mounted) {
                                                            inform(c, '$e');
                                                          }
                                                        }
                                                      },
                                                child: const Text('取消任务')),
                                          if (meeting)
                                            MeetingLifecycleActions(
                                                repository: widget.repository,
                                                meetingId: '${row['id']}',
                                                onChanged: () async {
                                                  await detail.load();
                                                  if (c.mounted) {
                                                    await m.load();
                                                  }
                                                },
                                                onDeleted: () {
                                                  Navigator.pop(c);
                                                  m.load();
                                                })
                                          else if (!intelligence &&
                                              detail.data is Map &&
                                              detail.data['status'] ==
                                                  'succeeded' &&
                                              detail.data[
                                                      'execution_version'] !=
                                                  null &&
                                              detail.data['version'] is int)
                                            TextButton.icon(
                                                onPressed: () {
                                                  final selectedVersion = detail
                                                      .data['version'] as int;
                                                  Navigator.push(
                                                      c,
                                                      MaterialPageRoute<void>(
                                                          builder: (_) => ReportDeliveryPage(
                                                              repository: ReportDeliveryRepository(
                                                                  repository
                                                                      .api,
                                                                  row['id']
                                                                      as String,
                                                                  selectedVersion))));
                                                },
                                                icon: const Icon(
                                                    Icons.ios_share_outlined),
                                                label:
                                                    const Text('按所选版本导出与分享报告'))
                                          else if (!meeting)
                                            TextButton(
                                                onPressed: () => inform(
                                                    c,
                                                    intelligence
                                                        ? '可查看本次情报的结构化成果和依据。'
                                                        : '已完成且来源有效的报告，可在详情按所选版本导出与分享。'),
                                                child: const Text('导出与来源说明')),
                                          if (!meeting && !intelligence) ...[
                                            TextButton.icon(
                                                onPressed: () => openArchive(
                                                    c,
                                                    row['id'] as String,
                                                    detail.data),
                                                icon: const Icon(Icons.history),
                                                label: const Text('报告历史归档')),
                                            if (reportResultAvailable(
                                                    detail.data) &&
                                                detail.data is Map &&
                                                detail.data[
                                                        'execution_version'] !=
                                                    null &&
                                                detail.data['version'] is int)
                                              TextButton.icon(
                                                  onPressed: () => openArchive(
                                                      c,
                                                      row['id'] as String,
                                                      detail.data,
                                                      previewCurrent: true),
                                                  icon: const Icon(
                                                      Icons.archive_outlined),
                                                  label: const Text('归档当前报告')),
                                          ],
                                        ]))))),
              ]));
  }
}
