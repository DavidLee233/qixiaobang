// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';
import 'model_admin_model.dart';

const _path = '/admin/models/task-routing';
const _names = {
  'decision': '经营决策',
  'report': '报告分析',
  'meeting_summary': '会议总结',
  'memory_extraction': '记忆提取',
  'intelligence': '情报判断',
};

class TaskRoutingPage extends StatefulWidget {
  final Api api;
  final List<Json> profiles;
  const TaskRoutingPage({super.key, required this.api, required this.profiles});

  @override
  State<TaskRoutingPage> createState() => _TaskRoutingState();
}

class _TaskRoutingState extends State<TaskRoutingPage> {
  late final model = ResourceModel(Repository(widget.api), _path);
  int revision = 0;

  Future<void> bind(Json route, String selected) async {
    final purpose = route['purpose'] as String;
    final token = widget.api.token;
    final endpoint = widget.api.dio.options.baseUrl;
    try {
      if (!await confirm(context, '更改${_names[purpose]}的模型',
          '此配置影响平台该用途的新任务。保存配置不会发送请求；已排队任务会核对配置版本。')) {
        return;
      }
      if (!mounted ||
          token != widget.api.token ||
          endpoint != widget.api.dio.options.baseUrl) {
        return;
      }
      await model.mutate('PUT', '$_path/$purpose', {
        'version': route['version'],
        'profile_id': selected.isEmpty ? null : selected,
      });
      if (mounted) await model.load();
    } catch (error) {
      if (mounted) await inform(context, adminError(error));
    } finally {
      if (mounted) setState(() => revision++);
    }
  }

  @override
  Widget build(BuildContext context) => DataPage(
        title: '按用途选择模型',
        model: model,
        content: (_, m) =>
            Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          const Text('当前只有经营决策接入生成任务。其他用途可预先配置，保存后不会启动任务。'),
          for (final route in rows(m.data))
            if (_names.containsKey(route['purpose']))
              Padding(
                padding: const EdgeInsets.only(top: 14),
                child: DropdownButtonFormField<String>(
                  key: ValueKey(
                      '${route['purpose']}-${route['version']}-$revision'),
                  initialValue: route['profile_id'] as String? ?? '',
                  decoration:
                      InputDecoration(labelText: _names[route['purpose']]),
                  isExpanded: true,
                  items: [
                    DropdownMenuItem(
                        value: '',
                        child: Text(route['purpose'] == 'decision' &&
                                route['version'] == 0
                            ? '尚未单独设置（沿用全平台默认）'
                            : '未配置')),
                    for (final p in widget.profiles)
                      DropdownMenuItem(
                          value: p['id'] as String,
                          enabled:
                              p['enabled'] == true && p['has_api_key'] == true,
                          child: Text('${p['name']}',
                              overflow: TextOverflow.ellipsis)),
                    if (route['profile_id'] != null &&
                        !widget.profiles
                            .any((p) => p['id'] == route['profile_id']))
                      DropdownMenuItem(
                          value: route['profile_id'] as String,
                          enabled: false,
                          child: const Text('模型配置已更新，请返回刷新')),
                  ],
                  onChanged: m.saving || m.loading
                      ? null
                      : (choice) {
                          if (choice != null &&
                              choice != (route['profile_id'] ?? '')) {
                            bind(route, choice);
                          }
                        },
                ),
              ),
          if (rows(m.data).any((route) =>
              route['purpose'] == 'decision' && route['version'] == 0))
            TextButton(
                onPressed: m.saving || m.loading
                    ? null
                    : () => bind(
                          rows(m.data).firstWhere(
                              (route) => route['purpose'] == 'decision'),
                          '',
                        ),
                child: const Text('不再沿用全平台默认模型')),
        ]),
      );
}
