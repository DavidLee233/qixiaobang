import 'dart:math';
import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import '../../core/resource.dart';
import 'voice_input_repository.dart';
import 'voice_recovery_repository.dart';

/// 字段页待消费回执。返回不清恢复定位，目标字段明确接收后再按原键比较清理。
class VoiceFieldResult {
  final String text, purpose, requestKey;
  final String? taskId;
  const VoiceFieldResult(this.text, this.purpose, this.requestKey, this.taskId);
}

/// 短语音只创建 ASR 意图；固定身份/端点、幂等键和来源，不创建聊天消息。
/// 未知写入先按键查询，不能点击重试便产生第二笔转写。没有自动轮询或模型调用。
class VoiceInputModel extends ChangeNotifier {
  final VoiceInputRepository backend;
  final VoiceRecoveryRepository? recovery;
  String _requestKey;
  String get requestKey => _requestKey;
  String? _recoveredTaskId;
  bool recoveryReady;
  bool _hasRecovery = false;
  bool get hasRecovery => active && _hasRecovery;
  bool get canRecord =>
      active &&
      recoveryReady &&
      !busy &&
      !hasRecovery &&
      !uncertain &&
      task == null;
  Json? _source, _task;
  String? _text, error;
  bool confirmed = false, busy = false, uncertain = false, _closed = false;

  /// 可注入仓储用于合成测试；实际页面必须使用 persistent 工厂，不能在
  /// 系统安全存储失败时退回内存模式，否则请求发出后会丢失恢复定位。
  VoiceInputModel(Repository repository, {String? key, this.recovery})
      : backend = VoiceInputRepository(repository.api),
        recoveryReady = recovery == null,
        _requestKey = key ??
            'voice-${List.generate(16, (_) => Random.secure().nextInt(256).toRadixString(16).padLeft(2, '0')).join()}';

  factory VoiceInputModel.persistent(Repository repository,
      {VoiceRecoveryStorage storage = const SecureVoiceRecoveryStorage(),
      String? key,
      String purpose = 'decision'}) {
    late VoiceInputModel model;
    final recovery = VoiceRecoveryRepository(repository.api,
        active: () => model.active, storage: storage, purpose: purpose);
    model = VoiceInputModel(repository, key: key, recovery: recovery);
    return model;
  }

  /// 打开页面只查本机定位，不发 HTTP，不恢复授权、不自动开始录音或转写。
  Future<void> initialize() async {
    if (!active || busy || recoveryReady || recovery == null) return;
    busy = true;
    error = null;
    notifyListeners();
    try {
      final intent = await recovery!.read();
      if (!active) return;
      _hasRecovery = uncertain = intent != null;
      if (intent != null) {
        _requestKey = intent.requestKey;
        _recoveredTaskId = intent.taskId;
        _source = _task = null;
        _text = null;
        confirmed = false;
      }
      recoveryReady = true;
    } catch (_) {
      if (active) {
        _hasRecovery = true;
        error = '本机恢复记录暂不可读或格式不兼容，已阻止新转写。请重查，或确认后清除本机记录。';
      }
    } finally {
      if (active) {
        busy = false;
        notifyListeners();
      }
    }
  }

  bool get active {
    if (!_closed && backend.active) return true;
    // 身份或端点变化后，已完成的私有转写也必须失效，不能只拦截迟到请求。
    // 不在getter通知监听者；下一次页面重建/操作读取即清缓存，避免构建中递归通知。
    _source = _task = null;
    _text = null;
    return false;
  }

  Json? get source => active ? _source : null;
  Json? get task => active ? _task : null;
  String? get text => active ? _text : null;

  void select(Json value) {
    if (!canRecord || source != null) return;
    if (value['kind'] != 'audio' ||
        value['id'] is! String ||
        value['version'] != 1) {
      return;
    }
    _source = {'kind': 'audio', 'id': value['id'], 'version': 1};
    notifyListeners();
  }

  void _accept(dynamic value) {
    final row = Map<String, dynamic>.from(value as Map);
    if (row['kind'] != 'voice' || row['id'] is! String || row['data'] is! Map) {
      throw const FormatException();
    }
    if (!VoiceRecoveryIntent.validId(row['id'] as String) ||
        (_recoveredTaskId != null && row['id'] != _recoveredTaskId) ||
        (_task != null && row['id'] != _task!['id'])) {
      throw const FormatException();
    }
    String? text;
    final result = row['data']['result'];
    if (row['status'] == 'succeeded' &&
        result is Map &&
        result['segments'] is List) {
      final parts = (result['segments'] as List).map((e) {
        if (e is! Map || e['content'] is! String) throw const FormatException();
        return e['content'] as String;
      }).toList();
      final value = parts.join('\n');
      if (value.trim().isEmpty || value.length > 20000) {
        throw const FormatException();
      }
      text = value;
    }
    _task = row;
    _text = text;
  }

  Future<void> _rememberTask() async {
    if (recovery == null || !active || _task == null) return;
    try {
      await recovery!.attach(requestKey, _task!['id'] as String);
      if (active) _recoveredTaskId = _task!['id'] as String;
    } catch (_) {
      if (active) error = '任务编号保存尚未确认；原请求定位仍保留，重新进入后可查询。';
    }
  }

  Future<void> submit() async {
    if (!active ||
        busy ||
        !recoveryReady ||
        hasRecovery ||
        !confirmed ||
        source == null ||
        task != null ||
        uncertain) {
      return;
    }
    busy = true;
    error = null;
    notifyListeners();
    try {
      if (recovery != null) {
        try {
          await recovery!.claim(requestKey);
        } catch (_) {
          if (active) {
            recoveryReady = false;
            _hasRecovery = true;
            error = '本机恢复信息未确认保存，未发送转写。请先重查本机记录。';
          }
          return;
        }
        if (!active) return;
        _hasRecovery = true;
      }
      final value = await backend.create(requestKey, source!);
      if (active) {
        _accept(value);
        await _rememberTask();
      }
    } catch (_) {
      if (active) {
        uncertain = true;
        error = '转写提交尚未确认，请先查询此请求；不会自动重复提交。';
      }
    } finally {
      if (active) {
        busy = false;
        notifyListeners();
      }
    }
  }

  Future<void> refresh() async {
    if (!active || busy || (task == null && !uncertain)) return;
    busy = true;
    error = null;
    notifyListeners();
    try {
      if (recovery != null) await recovery!.check(requestKey);
      if (!active) return;
      final id = task?['id'] as String? ?? _recoveredTaskId;
      if (id != null) {
        final value = await backend.read(id);
        if (!active) return;
        _accept(value);
        uncertain = false;
      } else {
        final data = await backend.lookup(requestKey);
        if (!active) return;
        if (data['items'] is! List || (data['items'] as List).length > 1) {
          throw const FormatException();
        }
        if ((data['items'] as List).isNotEmpty) {
          _accept((data['items'] as List).single);
          uncertain = false;
        } else {
          // 当前查询尚无记录不能证明原请求永不会提交，保持同键保护。
          error = '暂未查到已提交记录，请稍后再次查询；原音可在文件管理中核对。';
        }
      }
      await _rememberTask();
    } catch (_) {
      if (active) {
        _text = null;
        uncertain = true;
        error = '暂时无法读取转写，请检查网络和当前权限后手动刷新。';
      }
    } finally {
      if (active) {
        busy = false;
        notifyListeners();
      }
    }
  }

  Future<void> action(String action) async {
    if (!active ||
        busy ||
        uncertain ||
        task == null ||
        !{'retry', 'cancel'}.contains(action)) {
      return;
    }
    final data = task!['data'];
    if (action == 'retry' && (data is! Map || data['retry_allowed'] != true)) {
      return;
    }
    if (action == 'cancel' &&
        !{'blocked', 'queued', 'running'}.contains(task!['status'])) {
      return;
    }
    busy = true;
    error = null;
    notifyListeners();
    try {
      if (recovery != null) await recovery!.check(requestKey);
      if (!active) return;
      final value = await backend.action(
          task!['id'] as String, action, task!['version'] as int);
      if (active) {
        _accept(value);
        await _rememberTask();
      }
    } catch (_) {
      if (active) {
        uncertain = true;
        _text = null;
        error = '操作结果尚未确认，请先查询当前任务，不要重复操作。';
      }
    } finally {
      if (active) {
        busy = false;
        notifyListeners();
      }
    }
  }

  /// 仅清本机恢复定位，不撤销服务器任务、删除音频或退还额度。
  /// 回填文字前也走同一比较清理，失败保留页面和文字，供本人重试。
  Future<bool> forget({bool consuming = false}) async {
    if (!active || busy || (consuming && text == null)) return false;
    busy = true;
    error = null;
    notifyListeners();
    try {
      if (recovery != null) await recovery!.forget();
      if (!active) return false;
      _hasRecovery = uncertain = false;
      recoveryReady = true;
      _recoveredTaskId = null;
      _source = _task = null;
      _text = null;
      confirmed = false;
      // 明确结束旧意图后才发新键；旧页面迟到回执不能比较删除此新意图。
      _requestKey =
          'voice-${List.generate(16, (_) => Random.secure().nextInt(256).toRadixString(16).padLeft(2, '0')).join()}';
      return true;
    } catch (_) {
      if (active) error = '本机记录清理尚未确认，已保留当前页面；请重查后再操作。';
      return false;
    } finally {
      if (active) {
        busy = false;
        notifyListeners();
      }
    }
  }

  @override
  void dispose() {
    _closed = true;
    backend.close();
    _source = _task = null;
    _text = null;
    super.dispose();
  }
}
