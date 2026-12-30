import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import '../actions/action_repository.dart';
import 'matter_card.dart';
import 'matter_repository.dart';

/// 一个页面对应一个事项和一个版本上下文。快照始终只读，即便原版本带有
/// can_decide。操作过程中不并发刷新，不在等待用户确认期间自动切换版本。
class MatterModel extends ChangeNotifier {
  final MatterRepository repository;
  String? id;
  final int? snapshot;
  MatterModel(this.repository, {this.id, this.snapshot});

  MatterDetail? detail;
  // 本次选择的标题只在当前页面展示，不并入共享卡片或跨账号缓存。
  final sourceTitles = <MatterSource, String>{};
  final _loadingTitles = <MatterSource>{};
  final _titleErrors = <MatterSource, String>{};
  bool loadingTitle(MatterSource source) => _loadingTitles.contains(source);
  String? titleError(MatterSource source) => _titleErrors[source];
  Future<void> checkTitle(MatterSource source) async {
    final current = detail;
    if (!active ||
        current == null ||
        !current.card.sources.contains(source) ||
        !_loadingTitles.add(source)) {
      return;
    }
    _titleErrors.remove(source);
    _signal();
    try {
      final title = await repository.sourceTitle(source);
      if (active && identical(current, detail)) sourceTitles[source] = title;
    } catch (e) {
      if (active && identical(current, detail)) {
        _titleErrors[source] = e is ApiFailure ? e.message : '标题读取失败';
      }
    } finally {
      _loadingTitles.remove(source);
      _signal();
    }
  }

  bool busy = false, _closed = false, stale = false;
  String? error;
  ({String action, Json body})? _pending;

  bool get active => !_closed && repository.active;
  bool get retryable => _pending != null && active;
  bool get writable =>
      active && snapshot == null && !busy && !stale && !retryable;
  bool get canEdit =>
      writable && (id == null && detail == null || detail?.editable == true);
  bool get canSubmit => writable && detail?.submittable == true;
  bool get canWithdraw => writable && detail?.withdrawable == true;
  bool get canDecide => writable && detail?.canDecide == true;

  /// 只有最新详情可作为派发依据。即使快照与当前版本号相同也不开放，
  /// 批准人资格和版本还会在选人及派发时分别由服务端复核。
  ActionOrigin? get dispatchOrigin {
    final item = detail;
    if (!writable ||
        item == null ||
        item.status != 'approved' ||
        item.approverId == null ||
        item.approverId!.isEmpty) {
      return null;
    }
    final user = repository.currentUserId;
    if (user != null && user != item.approverId) return null;
    return (id: item.id, version: item.version);
  }

  void _signal() {
    if (!_closed) notifyListeners();
  }

  /// 授权变化、撤回或冲突后，禁止再次使用旧审批资料。主动重读也先隐藏
  /// 旧内容，避免失败时把上次可见的正文继续展示给原审批人。
  Future<void> load() async {
    final target = id ?? detail?.id;
    if (target == null || busy || !active) return;
    busy = true;
    detail = null;
    sourceTitles.clear();
    _titleErrors.clear();
    error = null;
    _pending = null;
    _signal();
    try {
      final value = await repository.read(target, version: snapshot);
      if (active) {
        detail = value;
        stale = false;
      }
    } catch (e) {
      _failure(e);
    } finally {
      busy = false;
      _signal();
    }
  }

  Future<bool> save(MatterCard draft) async {
    if (!canEdit) return false;
    final warning = draft.validate();
    if (warning != null) return _refuse(warning);
    return _start('save', {'card': draft.toJson()});
  }

  Future<bool> submit(String approverId, {required bool confirmed}) async {
    if (!canSubmit || !confirmed || approverId.trim().isEmpty) return false;
    final warning = detail!.card.validate(submit: true);
    if (warning != null) return _refuse(warning);
    return _start('submit', {'approver_id': approverId, 'confirmed': true});
  }

  Future<bool> decide(String outcome, String reason,
      {String? optionId, required bool confirmed}) async {
    if (!canDecide || !confirmed || !outcomes.containsKey(outcome)) {
      return false;
    }
    if (reason.trim().isEmpty || reason.trim().runes.length > 2000) {
      return _refuse('请填写 1 至 2000 字的审批理由');
    }
    if (outcome == 'approved' && detail!.card.optionName(optionId) == null) {
      return _refuse('请选择本版本中的方案');
    }
    return _start('decide', {
      'outcome': outcome,
      'reason': reason.trim(),
      'confirmed': true,
      if (outcome == 'approved') 'selected_option_id': optionId,
    });
  }

  Future<bool> withdraw() async => canWithdraw && await _start('withdraw', {});

  bool _refuse(String message) {
    error = message;
    _signal();
    return false;
  }

  Future<bool> _start(String action, Json fields) {
    _pending = (
      action: action,
      body: {
        if (detail != null) 'version': detail!.version,
        'request_key': matterKey(),
        ...fields,
      }
    );
    return retry();
  }

  /// 未收到明确回执时锁定原意图。仅按用户点击用原键、原版本和原内容重试，
  /// 不能因为网络超时就换键创建第二张卡。离开页面不落盘、不后台补发。
  Future<bool> retry() async {
    final intent = _pending;
    if (intent == null || !active || busy || snapshot != null) return false;
    busy = true;
    error = null;
    _signal();
    try {
      final result =
          await repository.change(detail, intent.action, intent.body);
      if (!active) return false;
      detail = result;
      id = result.id;
      _pending = null;
      return true;
    } catch (e) {
      _failure(e);
      return false;
    } finally {
      busy = false;
      _signal();
    }
  }

  void _failure(Object e) {
    final status = e is ApiFailure ? e.status : null;
    error = e is ApiFailure ? e.message : '未能确认事项结果，请重新核对';
    if (status != null && status >= 400 && status < 500 && status != 408) {
      _pending = null;
    }
    // 新建时没有可过期的事项版本。来源被删或版本变化应允许用户移除
    // 该来源后继续保存，不能锁死整份未落盘的草稿。
    if (!active ||
        const {401, 403}.contains(status) ||
        (id != null && const {404, 409, 410}.contains(status))) {
      stale = true;
      _pending = null;
      detail = null;
    }
  }

  @override
  void dispose() {
    _closed = true;
    sourceTitles.clear();
    _pending = null;
    detail = null;
    super.dispose();
  }
}
