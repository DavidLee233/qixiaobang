import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import 'evidence_admin_repository.dart';
import 'evidence_configuration.dart';

/// 页面只服务于进入时的登录和服务器。会话通知主动撤销页面，异步边界再核对，
/// 防止旧权限结果触发新身份的读取，或迟到的操作回执覆盖其他配置。
class EvidenceAdminModel extends ChangeNotifier {
  final EvidenceAdminRepository repository;
  final Listenable? _session;
  final String? _token;
  final String _endpoint;
  EvidenceKind kind = EvidenceKind.search;
  EvidenceConfiguration? _configuration;
  bool busy = false, _closed = false, _expired = false;
  String? error, notice;

  EvidenceAdminModel(this.repository, {Listenable? session})
      : _token = repository.api.token,
        _endpoint = repository.api.dio.options.baseUrl,
        _session = session {
    _session?.addListener(checkSession);
  }

  bool get active =>
      !_closed &&
      !_expired &&
      _token?.isNotEmpty == true &&
      _token == repository.api.token &&
      _endpoint == repository.api.dio.options.baseUrl;
  EvidenceConfiguration? get configuration => active ? _configuration : null;

  bool checkSession() {
    if (active) return true;
    if (!_closed && !_expired) {
      _expired = true;
      _configuration = null;
      notice = null;
      error = '身份或服务器已变化，请重新进入页面。';
      busy = false;
      notifyListeners();
    }
    return false;
  }

  /// 同一时刻只执行一次操作。失败后撤下旧编辑器，必须人工刷新并重新鉴权，
  /// 即使响应丢失也不自动重放。切换、刷新都先清空旧数据。
  Future<void> _run(Future<void> Function() request) async {
    if (!checkSession() || busy) return;
    busy = true;
    notice = error = null;
    notifyListeners();
    try {
      if (checkSession()) await request();
    } catch (e) {
      if (checkSession()) {
        _configuration = null;
        error = evidenceError(e);
      }
    } finally {
      if (checkSession()) {
        busy = false;
        notifyListeners();
      }
    }
  }

  Future<void> load([EvidenceKind? selection]) async {
    if (!checkSession() || busy) return;
    kind = selection ?? kind;
    _configuration = null;
    await _run(() async {
      if (!await repository.access()) throw ApiFailure('', status: 403);
      if (!checkSession()) return;
      final value = await repository.read(kind);
      if (checkSession()) _configuration = value;
    });
  }

  // 每次读取或写入都会生成新的不可变快照，即使版本恰好相同，旧确认也无效。
  bool _current(EvidenceConfiguration seen) =>
      checkSession() && !busy && identical(seen, _configuration);

  Future<void> save(
      EvidenceConfiguration seen, EvidenceDraft draft, String key) async {
    if (!_current(seen)) return;
    final invalid = draft.validate(seen, key);
    if (invalid != null) {
      error = invalid;
      notice = null;
      notifyListeners();
      return;
    }
    await _run(() async {
      final result = await repository.save(seen, draft, key);
      if (!checkSession()) return;
      _configuration = result;
      notice = '草稿已保存，当前生效设置未改变。';
    });
  }

  Future<void> change(EvidenceConfiguration seen, EvidenceAction action,
      {required bool confirmed}) async {
    if (!_current(seen) || !confirmed) return;
    final publish = action == EvidenceAction.publish;
    if (publish ? seen.draft == null : seen.state == EvidenceState.disabled) {
      return;
    }
    // 部署调整名单、供应商指纹或 OCR 首项不会修改已存草稿。旧配置
    // 仍可读取和停用，但不能凭原有版本号重新发布到不再匹配的目标。
    if (publish && seen.draftTargetError != null) {
      error = seen.draftTargetError;
      notice = null;
      notifyListeners();
      return;
    }
    await _run(() async {
      final result = await repository.change(seen, action);
      if (!checkSession()) return;
      _configuration = result;
      notice = publish ? '草稿已发布，调用仍受部署和租户许可限制。' : '服务已停用，不会自动恢复部署配置。';
    });
  }

  Future<void> probe(EvidenceConfiguration seen) async {
    if (!_current(seen) || seen.draft == null) return;
    // 离线测试针对已保存的协议，不能拿同名新供应商替代已失效的旧快照。
    if (seen.providerExpired(seen.draft?.provider)) {
      error = seen.draftTargetError;
      notice = null;
      notifyListeners();
      return;
    }
    await _run(() async {
      final result = await repository.probe(seen);
      if (!checkSession()) return;
      notice =
          '版本 ${seen.version} 离线合成测试通过，${result.samples} 个样本，耗时 ${result.elapsed} 毫秒。未调用外部服务，未验证密钥。';
    });
  }

  @override
  void dispose() {
    _session?.removeListener(checkSession);
    _closed = true;
    _configuration = null;
    super.dispose();
  }
}
