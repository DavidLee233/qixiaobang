import 'dart:async';

// 字体继承项目离线主题；保持现有 Material 兼容入口。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/resource.dart';

/// 仅保存本人的情报关联意愿；不读取企业正文/记忆，不调用搜索或模型。
/// 绑定打开时的身份和服务地址，失效后永久关闭此端口，不能恢复字段后复用。
/// 检查与Repository调用之间没有await，确认期间换账号不会向新身份提交。
class _AssociationBackend {
  final Repository repository;
  final String? _token;
  final String _baseUrl;
  bool _invalidated = false;
  static const path = '/intelligence/association';

  _AssociationBackend(this.repository)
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

  Future<dynamic> read() {
    _check();
    return repository.get(path);
  }

  Future<dynamic> write(Json body) {
    _check();
    // PUT仅显式发送一次；版本来自当前成功GET，冲突/未知结果不重放。
    return repository.write('PUT', path, body);
  }
}

/// 页面Model负责草稿、确认、乐观锁与读回；实际权限及证据判定由后端执行。
/// 读取开始/失败清缓存；操作代次覆盖弹窗、PUT和GET，离页或身份变化拒绝迟到值。
class _AssociationModel extends ChangeNotifier {
  final _AssociationBackend backend;
  int? version;
  bool useCompanyProfile = false, useMemories = false;
  String changeRule = 'legacy';
  bool loading = false, saving = false, confirming = false;
  String? error, notice;
  bool _closed = false, _sessionLost = false;
  int _generation = 0;

  _AssociationModel(Repository repository)
      : backend = _AssociationBackend(repository);

  bool get editable =>
      !_closed && backend.active && version != null && !loading && !saving;

  void _signal() {
    if (!_closed) notifyListeners();
  }

  void _clear() {
    version = null;
    useCompanyProfile = useMemories = false;
    changeRule = 'legacy';
  }

  bool verifySession() {
    if (_closed) return false;
    if (backend.active) return true;
    if (!_sessionLost) {
      _sessionLost = true;
      _generation++;
      _clear();
      loading = saving = confirming = false;
      notice = null;
      error = '账号或服务地址已变化，请返回后重新打开';
      _signal();
    }
    return false;
  }

  void invalidate() {
    backend.invalidate();
    verifySession();
  }

  bool _current(int generation) =>
      !_closed && verifySession() && generation == _generation;

  Json _decode(dynamic value) {
    if (value is! Map<String, dynamic> ||
        value['version'] is! int ||
        (value['version'] as int) < 0) {
      throw ApiFailure('关联设置响应格式不符合契约');
    }
    // 旧接口缺少新增字段时安全默认；显式坏类型/未知规则不能默认为已授权。
    // 版本不猜0：没有有效GET版本就不开放写入，也不保存契约外的私有字段。
    final company = value.containsKey('use_company_profile')
        ? value['use_company_profile']
        : false;
    final memories =
        value.containsKey('use_memories') ? value['use_memories'] : false;
    final rule =
        value.containsKey('change_rule') ? value['change_rule'] : 'legacy';
    if (company is! bool ||
        memories is! bool ||
        (rule != 'legacy' && rule != 'evidence-v1' && rule != 'baseline-v1')) {
      throw ApiFailure('关联设置响应格式不符合契约');
    }
    return {
      'version': value['version'],
      'use_company_profile': company,
      'use_memories': memories,
      'change_rule': rule,
    };
  }

  void _accept(Json value) {
    version = value['version'] as int;
    useCompanyProfile = value['use_company_profile'] as bool;
    useMemories = value['use_memories'] as bool;
    changeRule = value['change_rule'] as String;
  }

  /// 不回显ApiFailure原message、编号或未过滤响应；只映射安全固定中文。
  String _failure(Object failure, {bool writing = false}) =>
      switch (failure is ApiFailure ? failure.status : null) {
        400 || 422 => '设置未被接受，请刷新后核对关联选项与变化规则。',
        401 => '登录已失效，请返回后重新登录。',
        403 => '当前无权修改情报关联，请核对授权后重新打开。',
        409 => '配置已变化，未自动重试。请刷新并核对后重新保存。',
        _ => writing ? '保存结果未确认，未自动重试。请先刷新核对服务端设置。' : '读取失败，已清除缓存。请手动刷新后重试。',
      };

  Future<void> refresh() async {
    if (!verifySession() || loading || saving) return;
    final generation = ++_generation;
    _clear();
    error = notice = null;
    loading = true;
    _signal();
    try {
      final value = await backend.read();
      if (_current(generation)) _accept(_decode(value));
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

  Future<void> save(Future<bool> Function() confirm) async {
    if (!verifySession() || !editable) return;
    final generation = ++_generation;
    final body = <String, dynamic>{
      'version': version,
      'use_company_profile': useCompanyProfile,
      'use_memories': useMemories,
      'change_rule': changeRule,
      'confirmed': false,
    };
    // 快照先于确认冻结；即使原来已启用，每次保存任何非默认选择也要重新确认。
    // 基线规则同样属于明确选择；即便未启用私有背景，也必须逐次确认。
    confirming = useCompanyProfile ||
        useMemories ||
        changeRule == 'evidence-v1' ||
        changeRule == 'baseline-v1';
    saving = true;
    error = notice = null;
    _signal();
    bool writing = false;
    try {
      if (confirming) {
        final accepted = await confirm();
        if (!_current(generation) || !accepted) return;
        body['confirmed'] = true;
      }
      if (!_current(generation)) return;
      confirming = false;
      _signal();
      writing = true;
      await backend.write(body);
      if (!_current(generation)) return;
      writing = false;
      _clear();
      _signal();
      final value = await backend.read();
      if (!_current(generation)) return;
      final readback = _decode(value);
      // PUT回执不当配置真值；旧后端忽略字段/并发改写时不能谎报保存成功。
      // 同值保存可能不增加版本，因此只拒绝倒退或与本次意图不同的GET结果。
      if ((readback['version'] as int) < (body['version'] as int) ||
          ['use_company_profile', 'use_memories', 'change_rule']
              .any((key) => readback[key] != body[key])) {
        error = '服务端读回与本次提交不一致，请刷新核对后再保存。';
        return;
      }
      _accept(readback);
      notice = '设置已保存并从服务端核对';
    } catch (failure) {
      if (_current(generation)) {
        _clear();
        error = _failure(failure, writing: writing);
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

/// 只管理情报模型关联意愿，不展示/下载私有材料，不把私有上下文当外部证据。
class IntelligenceAssociationPage extends StatefulWidget {
  final Repository repository;
  const IntelligenceAssociationPage({super.key, required this.repository});

  @override
  State<IntelligenceAssociationPage> createState() =>
      _IntelligenceAssociationPageState();
}

class _IntelligenceAssociationPageState
    extends State<IntelligenceAssociationPage> with WidgetsBindingObserver {
  late final _AssociationModel model;
  Timer? sessionWatch;

  @override
  void initState() {
    super.initState();
    model = _AssociationModel(widget.repository)..addListener(_changed);
    WidgetsBinding.instance.addObserver(this);
    // Api没有身份/地址Listenable；与自动扫描页一致只轮询本机字段，不联网。
    sessionWatch = Timer.periodic(
        const Duration(milliseconds: 500), (_) => model.verifySession());
    unawaited(model.refresh());
  }

  void _changed() {
    if (mounted) setState(() {});
  }

  @override
  void didUpdateWidget(covariant IntelligenceAssociationPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.repository, widget.repository)) model.invalidate();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) model.verifySession();
  }

  Future<bool> _confirm() async =>
      await showDialog<bool>(
        context: context,
        builder: (dialogContext) => ListenableBuilder(
          listenable: model,
          builder: (_, child) => AlertDialog(
            title: const Text('确认情报关联与变化规则'),
            content: SingleChildScrollView(
                child: Text(!model.backend.active
                    ? '账号或服务地址已变化，请取消并返回后重新打开。'
                    : '按本页所选，仅将已发布企业经营字段和本人相关、有效且已确认的记忆，'
                        '发送给已配置的情报模型用于判断；不会拼到公开搜索，沿用原任务预算，可能产生模型费用。'
                        '\n\n更改会使旧情报及自动计划授权失效，需到自动扫描页另存确认。'
                        '\n\n${model.changeRule == 'baseline-v1' ? _baselineExplanation : _evidenceExplanation}')),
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

  @override
  void dispose() {
    sessionWatch?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    model.removeListener(_changed);
    model.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('情报关联与变化规则'), actions: [
          IconButton(
              tooltip: '刷新',
              onPressed: model.loading || model.saving || !model.backend.active
                  ? null
                  : () => model.refresh(),
              icon: const Icon(Icons.refresh)),
        ]),
        body: ListView(padding: const EdgeInsets.all(20), children: [
          const Text('只按你的选择将已发布企业经营字段、本人相关有效确认记忆用于情报模型判断。'
              '仅发送给已配置的情报模型，不会拼到公开搜索；沿用原任务预算，可能产生模型费用。'),
          const SizedBox(height: 12),
          const Text('更改会使旧情报及自动计划授权失效，需到自动扫描页另存确认。'),
          const SizedBox(height: 12),
          const Text('可核验变化规则：须有两个时间点的网页证据才能断言事实变化；私有上下文不是外部证据。'),
          if (model.loading || (model.saving && !model.confirming))
            const Padding(
                padding: EdgeInsets.symmetric(vertical: 16),
                child: LinearProgressIndicator()),
          if (model.error != null)
            Padding(
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: Text(model.error!,
                    style:
                        TextStyle(color: Theme.of(context).colorScheme.error))),
          if (model.notice != null) Text(model.notice!),
          SwitchListTile(
              key: const ValueKey('association-company'),
              contentPadding: EdgeInsets.zero,
              title: const Text('使用已发布企业经营资料'),
              value: model.useCompanyProfile,
              onChanged: model.editable
                  ? (value) {
                      if (model.verifySession()) {
                        setState(() => model.useCompanyProfile = value);
                      }
                    }
                  : null),
          SwitchListTile(
              key: const ValueKey('association-memories'),
              contentPadding: EdgeInsets.zero,
              title: const Text('使用本人相关确认记忆'),
              value: model.useMemories,
              onChanged: model.editable
                  ? (value) {
                      if (model.verifySession()) {
                        setState(() => model.useMemories = value);
                      }
                    }
                  : null),
          const SizedBox(height: 16),
          DropdownButtonFormField<String>(
              key: ValueKey('association-rule-${model.changeRule}'),
              initialValue: model.changeRule,
              isExpanded: true,
              decoration: const InputDecoration(labelText: '变化判断规则'),
              items: const [
                DropdownMenuItem(value: 'legacy', child: Text('旧版规则')),
                DropdownMenuItem(value: 'evidence-v1', child: Text('可核验变化规则')),
                DropdownMenuItem(value: 'baseline-v1', child: Text('跨周期事实基线')),
              ],
              onChanged: model.editable
                  ? (value) {
                      if (model.verifySession() && value != null) {
                        setState(() => model.changeRule = value);
                      }
                    }
                  : null),
          if (model.changeRule == 'baseline-v1') ...[
            const SizedBox(height: 12),
            const Text(_baselineExplanation),
          ],
          const SizedBox(height: 20),
          FilledButton(
              onPressed: model.editable ? () => model.save(_confirm) : null,
              child: const Text('保存设置')),
        ]),
      );
}

/// 配置页和确认框共用同一说明，避免授权前后对基线推进条件的理解不同。
/// 仅解释后端规则，不在手机建立、推进或推断事实基线。
const _baselineExplanation = '跨周期事实基线：第一次有效采样建立基线，不提醒；'
    '同一主体、指标、期间、单位和站点，后续有更新发布时间且值变化时才提醒。'
    '不同期间或单位各自建立基线；用量未经可靠核验时不推进基线。'
    '仅按可定位引文中的事实值比较，不代表语义理解或真实判断质量已验证。';

const _evidenceExplanation = '可核验变化规则要求两个时间点的网页证据才能断言事实变化；'
    '私有上下文不是外部证据。';
