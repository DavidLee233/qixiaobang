import 'dart:async';

// 项目沿用官方 Material 兼容入口，字体继承应用的 QxbSans/QxbSerif。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/resource.dart';

/// 页面专属数据端口：只读自动扫描配置/历史，显式 PUT 保存设置。
/// 不访问凭据、设备、NAS 或搜索服务；所有权限及调度仍由服务端裁定。
/// 捕获打开页时的会话和地址，每次调用前同步复核，避免确认弹窗期间
/// 切换账号后，把旧关键词提交到新身份。失效后本实例永久停止访问。
class _AutomationBackend {
  final Repository repository;
  final String? _token;
  final String _baseUrl;
  bool _invalidated = false;

  _AutomationBackend(this.repository)
      : _token = repository.api.token,
        _baseUrl = repository.api.dio.options.baseUrl;

  bool get active {
    if (repository.api.token != _token ||
        repository.api.dio.options.baseUrl != _baseUrl) {
      _invalidated = true;
    }
    return !_invalidated;
  }

  void invalidate() => _invalidated = true;

  void _check() {
    if (!active) throw ApiFailure('账号或服务地址已变化，请返回后重新打开');
  }

  Future<dynamic> configuration() {
    _check();
    // Api 已剥离 HTTP 的 data 外壳，Repository 负责项目统一的转换。
    return repository.get('/intelligence/automation');
  }

  Future<dynamic> runs(int page) {
    _check();
    return repository
        .get('/intelligence/automation/runs', {'page': page, 'page_size': 20});
  }

  Future<dynamic> save(Json body) {
    _check();
    // 不使用重试或自动重放；乐观锁版本只取自本页成功的 GET。
    return repository.write('PUT', '/intelligence/automation', body);
  }
}

/// MVVM 状态：将草稿、成功读取的版本与在途操作分开。
/// 刷新先清空配置、历史和草稿，任何读取失败均不保留旧授权下的数据。
/// 一个操作代次覆盖确认、写入与读回；离页或会话变化会使迟到响应失效。
/// 写入失败（包括 409 和结果未知）后必须手动 GET，绝不猜测新版本重投。
class _AutomationModel extends ChangeNotifier {
  final _AutomationBackend backend;
  Json? configuration;
  List<Json> runs = [];
  bool enabled = false, loading = false, saving = false, confirming = false;
  String keywords = '', interval = '';
  String? error, notice;
  int page = 1, total = 0, formRevision = 0;
  int _generation = 0;
  bool _closed = false;

  _AutomationModel(Repository repository)
      : backend = _AutomationBackend(repository);

  bool get editable =>
      !_closed &&
      backend.active &&
      configuration != null &&
      !loading &&
      !saving;
  bool get hasPrevious => page > 1;
  bool get hasNext => page * 20 < total;

  void _signal() {
    if (!_closed) notifyListeners();
  }

  void _clear() {
    configuration = null;
    runs = [];
    enabled = false;
    keywords = interval = '';
    total = 0;
    formRevision++;
  }

  bool verifySession() {
    if (_closed) return false;
    if (backend.active) return true;
    _generation++;
    _clear();
    loading = saving = confirming = false;
    notice = null;
    error = '账号或服务地址已变化，请返回后重新打开';
    _signal();
    return false;
  }

  void invalidate() {
    backend.invalidate();
    verifySession();
  }

  bool _current(int generation) =>
      !_closed && verifySession() && generation == _generation;

  /// 只把稳定状态码翻译成可操作提示。ApiFailure.message、requestId、
  /// 未知 attention/reason 均可能来自原始响应，不直接拼入界面或日志。
  String _failure(Object failure, {bool write = false}) {
    final status = failure is ApiFailure ? failure.status : null;
    return switch (status) {
      400 || 422 => '设置未被接受，请刷新后检查周期和公开关键词。',
      401 => '登录已失效，请返回后重新登录。',
      403 => '当前无权访问自动扫描，请核对授权后重新打开。',
      409 => '配置已变化，未自动重试。请刷新并核对后重新保存。',
      _ => write ? '保存结果未确认，未自动重试。请先刷新核对服务端设置。' : '读取失败，已清除缓存。请手动刷新后重试。',
    };
  }

  Json _parseConfiguration(dynamic value) {
    if (value is! Map<String, dynamic> ||
        value['version'] is! int ||
        (value['version'] as int) < 0 ||
        value['enabled'] is! bool ||
        value['deployment_ready'] is! bool) {
      throw ApiFailure('自动扫描配置格式不符合契约');
    }
    final hours = value['interval_hours'] ?? 24;
    final queries = value['queries'] ?? <String>[];
    if (hours is! int ||
        hours < 1 ||
        hours > 168 ||
        queries is! List ||
        queries.length > 3 ||
        queries.any((q) => q is! String || q.runes.length > 160)) {
      throw ApiFailure('自动扫描配置格式不符合契约');
    }
    // 仅保留页面所需白名单字段，不缓存或展示契约外的凭据/原始正文。
    return {
      'version': value['version'],
      'enabled': value['enabled'],
      'interval_hours': hours,
      'queries': List<String>.from(queries),
      'next_run_at': _time(value['next_run_at']),
      'attention': value['attention'] != null,
      'deployment_ready': value['deployment_ready'],
    };
  }

  Future<void> _read(int generation, int requestedPage) async {
    // 两个只读请求可并行；全部成功且仍为原会话才整体发布，避免半新半旧。
    final results = await Future.wait([
      backend.configuration(),
      backend.runs(requestedPage),
    ]);
    if (!_current(generation)) return;
    final config = _parseConfiguration(results[0]);
    final history = results[1];
    if (history is! Map<String, dynamic> ||
        history['items'] is! List ||
        history['total'] is! int ||
        (history['total'] as int) < 0 ||
        history['page'] != requestedPage ||
        history['page_size'] != 20) {
      throw ApiFailure('自动扫描历史格式不符合契约');
    }
    final records = <Json>[];
    for (final item in history['items'] as List) {
      if (item is! Map ||
          item['id'] is! String ||
          item['status'] is! String ||
          item['source_count'] is! int ||
          (item['source_count'] as int) < 0) {
        throw ApiFailure('自动扫描记录格式不符合契约');
      }
      records.add({
        'status': item['status'],
        'created_at': _time(item['created_at']),
        'source_count': item['source_count'],
        // 只映射已约定的限额原因。未知内容不得进入展示层或本地存储。
        'limit_hint': switch (item['reason']) {
          'external_sources_busy' => '外部资料服务正忙，本次扫描已停止。',
          'external_sources_budget_exhausted' => '今日外部资料处理已达上限，本次扫描已停止。',
          _ => null,
        },
        'has_reason': item['reason'] != null,
      });
    }
    configuration = config;
    enabled = config['enabled'] as bool;
    interval = '${config['interval_hours']}';
    keywords = (config['queries'] as List<String>).join('\n');
    formRevision++;
    runs = records;
    page = requestedPage;
    total = history['total'] as int;
  }

  Future<void> refresh({int requestedPage = 1}) async {
    if (!verifySession() || saving || loading) return;
    final generation = ++_generation;
    _clear();
    error = notice = null;
    loading = true;
    _signal();
    try {
      await _read(generation, requestedPage);
    } catch (failure) {
      if (_current(generation)) {
        _clear();
        error = _failure(failure);
      }
    } finally {
      if (_current(generation)) {
        loading = false;
        _signal();
      }
    }
  }

  Future<void> save(Future<bool> Function(List<String>) confirm) async {
    if (!verifySession() || !editable) return;
    final hours = int.tryParse(interval.trim());
    final queries = keywords.trim().isEmpty
        ? <String>[]
        : keywords.split('\n').map((q) => q.trim()).toList();
    if (hours == null || hours < 1 || hours > 168) {
      error = '扫描周期须为 1～168 的整数小时。';
      _signal();
      return;
    }
    if (queries.length > 3 ||
        queries.any((q) => q.isEmpty || q.runes.length > 160) ||
        (enabled && queries.isEmpty)) {
      error = '启用时请填写 1～3 条公开关键词，每行一条，每条 1～160 字符。';
      _signal();
      return;
    }
    final generation = ++_generation;
    final body = <String, dynamic>{
      'version': configuration!['version'],
      'enabled': enabled,
      'interval_hours': hours,
      'queries': queries,
      'confirmed': false,
    };
    saving = true;
    confirming = enabled;
    error = notice = null;
    _signal();
    bool writing = false;
    try {
      // 每次保存 enabled=true 都确认，包括已启用配置的周期/关键词编辑。
      // 快照先于弹窗冻结，忙碌时禁用编辑，取消完全不调用写端口。
      if (body['enabled'] == true) {
        final accepted = await confirm(List<String>.unmodifiable(queries));
        if (!_current(generation) || !accepted) return;
        body['confirmed'] = true;
      }
      if (!_current(generation)) return;
      confirming = false;
      _signal();
      writing = true;
      await backend.save(body);
      if (!_current(generation)) return;
      writing = false;
      _clear();
      _signal();
      // PUT 回执不当作配置真值；读回成功后才展示“已保存”。
      await _read(generation, 1);
      if (_current(generation)) notice = '设置已保存并从服务端读回';
    } catch (failure) {
      if (_current(generation)) {
        _clear();
        error = _failure(failure, write: writing);
      }
    } finally {
      if (_current(generation)) {
        saving = confirming = false;
        _signal();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    backend.invalidate();
    _clear();
    super.dispose();
  }
}

String? _time(dynamic value) {
  final date = value is String ? DateTime.tryParse(value)?.toLocal() : null;
  if (date == null) return null;
  return '${date.year}-${date.month.toString().padLeft(2, '0')}-'
      '${date.day.toString().padLeft(2, '0')} '
      '${date.hour.toString().padLeft(2, '0')}:'
      '${date.minute.toString().padLeft(2, '0')}';
}

/// 本页只管理本人公开关键词自动扫描。调度是否运行取决于服务端部署、
/// 情报主开关和活动方向；页面开关不代表已采集、生成成功或推送送达。
class IntelligenceAutomationPage extends StatefulWidget {
  final Repository repository;
  const IntelligenceAutomationPage({super.key, required this.repository});

  @override
  State<IntelligenceAutomationPage> createState() =>
      _IntelligenceAutomationPageState();
}

class _IntelligenceAutomationPageState extends State<IntelligenceAutomationPage>
    with WidgetsBindingObserver {
  late final _AutomationModel model;
  final keywords = TextEditingController();
  final interval = TextEditingController();
  Timer? sessionWatch;
  int formRevision = -1;

  @override
  void initState() {
    super.initState();
    model = _AutomationModel(widget.repository)..addListener(_changed);
    WidgetsBinding.instance.addObserver(this);
    // 现有 Api 的 token/baseUrl 不是 Listenable，轻量检查只读本机字段，
    // 不发网络；同时在操作前、异步返回及恢复前台时同步复核。
    sessionWatch = Timer.periodic(const Duration(milliseconds: 500), (_) {
      if (model.backend.active) {
        model.verifySession();
      } else if (model.configuration != null ||
          model.error == null ||
          model.loading ||
          model.saving) {
        model.verifySession();
      }
    });
    unawaited(model.refresh());
  }

  void _changed() {
    if (!mounted) return;
    if (formRevision != model.formRevision) {
      formRevision = model.formRevision;
      keywords.text = model.keywords;
      interval.text = model.interval;
    }
    setState(() {});
  }

  @override
  void didUpdateWidget(covariant IntelligenceAutomationPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.repository, widget.repository)) model.invalidate();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) model.verifySession();
  }

  Future<bool> _confirm(List<String> queries) async {
    if (!mounted) return false;
    return await showDialog<bool>(
          context: context,
          builder: (dialogContext) => ListenableBuilder(
            listenable: model,
            builder: (_, child) => AlertDialog(
              title: const Text('确认公开关键词与周期调用'),
              content: SingleChildScrollView(
                child: Text(!model.backend.active
                    ? '账号或服务地址已变化，请取消并返回后重新打开。'
                    : '本次关键词：\n${queries.join('\n')}\n\n'
                        '请确认所有关键词均可公开检索，不含个人或企业敏感信息；'
                        '允许系统周期发送给配置的搜索/模型服务，并可能产生用量。'),
              ),
              actions: [
                TextButton(
                    onPressed: () => Navigator.pop(dialogContext, false),
                    child: const Text('取消')),
                FilledButton(
                    onPressed: model.backend.active
                        ? () => Navigator.pop(dialogContext, true)
                        : null,
                    child: const Text('确认并保存')),
              ],
            ),
          ),
        ) ??
        false;
  }

  @override
  void dispose() {
    sessionWatch?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    model.removeListener(_changed);
    model.dispose();
    keywords.dispose();
    interval.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final config = model.configuration;
    final editable = model.editable;
    return Scaffold(
      appBar: AppBar(title: const Text('自动联网与定时扫描'), actions: [
        IconButton(
            tooltip: '刷新',
            onPressed: model.loading || model.saving || !model.backend.active
                ? null
                : () => model.refresh(),
            icon: const Icon(Icons.refresh)),
      ]),
      body: ListView(
        padding: const EdgeInsets.all(20),
        children: [
          const Text('仅使用公开关键词及白名单网页。须先开启情报主开关并保持至少一个活动方向；'
              '自动扫描默认部署关闭，页面保存不代表部署已启用。'),
          const SizedBox(height: 8),
          const Text('周期最短 1 小时，最长 168 小时；错过不补跑。空来源表示证据不足，'
              '不代表没有变化；未知采集不自动重发。云推送不在本轮范围。'),
          if (model.loading || model.saving) ...[
            const SizedBox(height: 12),
            if (!model.confirming) const LinearProgressIndicator(),
            Text(model.saving ? '正在确认、保存或读回，请稍候' : '正在读取配置与执行记录'),
          ],
          if (model.error != null)
            Padding(
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: Text(model.error!,
                    style:
                        TextStyle(color: Theme.of(context).colorScheme.error))),
          if (model.notice != null) Text(model.notice!),
          if (config != null) ...[
            const SizedBox(height: 16),
            Text(config['deployment_ready'] == true
                ? '部署已就绪'
                : '部署未启用：不会运行自动扫描'),
            if (config['attention'] == true)
              const Text('需确认：请核对情报主开关、活动方向、公开关键词授权及部署配置。'),
            Text('下次计划（本机时间）：${config['next_run_at'] ?? '暂无计划'}'),
          ],
          SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('启用自动扫描'),
              value: model.enabled,
              onChanged: editable
                  ? (value) {
                      if (model.verifySession()) {
                        setState(() => model.enabled = value);
                      }
                    }
                  : null),
          TextField(
              key: const ValueKey('automation-keywords'),
              controller: keywords,
              enabled: editable,
              minLines: 3,
              maxLines: 5,
              decoration: const InputDecoration(
                  labelText: '公开关键词', helperText: '每行一条，共 1～3 条；每条最多 160 字符'),
              onChanged: (value) {
                if (model.verifySession()) model.keywords = value;
              }),
          const SizedBox(height: 16),
          TextField(
              key: const ValueKey('automation-interval'),
              controller: interval,
              enabled: editable,
              keyboardType: TextInputType.number,
              decoration: const InputDecoration(
                  labelText: '扫描周期（小时）', helperText: '1～168 小时，默认 24 小时'),
              onChanged: (value) {
                if (model.verifySession()) model.interval = value;
              }),
          const SizedBox(height: 16),
          FilledButton(
              onPressed: editable ? () => model.save(_confirm) : null,
              child: const Text('保存设置')),
          const SizedBox(height: 24),
          Text('最近执行记录', style: Theme.of(context).textTheme.titleLarge),
          if (config != null && model.runs.isEmpty) const Text('暂无自动扫描执行记录'),
          for (final run in model.runs) _runCard(run),
          if (config != null)
            Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
              TextButton(
                  onPressed: editable && model.hasPrevious
                      ? () => model.refresh(requestedPage: model.page - 1)
                      : null,
                  child: const Text('上一页')),
              Text('第 ${model.page} 页 · 共 ${model.total} 条'),
              TextButton(
                  onPressed: editable && model.hasNext
                      ? () => model.refresh(requestedPage: model.page + 1)
                      : null,
                  child: const Text('下一页')),
            ]),
        ],
      ),
    );
  }

  Widget _runCard(Json run) => Card(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(switch (run['status']) {
              'queued' => '等待采集',
              'running' => '正在采集',
              'enqueued' => '已交情报任务，请到扫描记录查看',
              'empty' => '来源为空：证据不足，不能判断没有变化',
              'blocked' => run['limit_hint'] as String? ?? '执行受阻，请核对授权及部署配置',
              'failed' => '采集失败，等待人工核对',
              'cancelled' => '已取消',
              _ => '采集结果未知，不自动重发，请人工核对',
            }),
            Text('执行时间（本机时间）：${run['created_at'] ?? '未提供'}'),
            Text('来源数：${run['source_count']}'),
            if (run['has_reason'] == true && run['limit_hint'] == null)
              const Text('存在执行说明，请在核对授权或部署配置后查看后续扫描记录。'),
          ]),
        ),
      );
}
