import 'dart:math';
import 'dart:async';
import 'package:dio/dio.dart';

import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import '../../core/chat_stream.dart';
import 'chat_sources.dart';

/// 服务端持久任务的只读快照。未知状态保守展示，不推断回答或完成。
class ChatRun {
  final String id, status;
  final String? errorCode;
  final int version;
  final String? answer;
  final List<Map<String, dynamic>> evidence;
  final ChatSourceStatus? sourceStatus;
  ChatRun(Map<String, dynamic> data)
      : id = data['id'] as String,
        status = data['status'] as String? ?? 'unknown',
        errorCode = data['error_code'] as String?,
        version = data['version'] as int? ?? 0,
        answer = data['answer'] as String?,
        sourceStatus = data['source_status'] is Map
            ? ChatSourceStatus(data['source_status'] as Map)
            : null,
        evidence = (data['evidence'] as List?)
                ?.whereType<Map>()
                .map((row) => Map<String, dynamic>.from(row))
                .toList() ??
            [];

  bool get canCancel =>
      status == 'blocked' || status == 'queued' || status == 'running';
  bool get receiving =>
      const {'queued', 'running', 'stopping'}.contains(status);

  ChatRun withoutContent() => ChatRun({
        'id': id,
        'version': version,
        'status': status,
        'error_code': errorCode,
      });

  /// 错误码只映射本地安全文案，不显示供应商原始异常或凭据。
  /// 未识别原因也保留任务编号供核对，不据此补发或推断零用量。
  String? get reason =>
      chatSourceError(errorCode) ??
      switch (errorCode) {
        null => null,
        'generation_not_connected' => '回答生成尚未接通，问题已保存',
        'chat_not_authorized' => '当前账号无权使用此对话，请确认登录账号或联系管理员核对权限',
        'model_not_ready' => '默认模型尚未就绪，请联系管理员检查模型配置',
        'conversation_busy' => '本对话已有排队或执行中的问题，请刷新查看进度，待处理结束后再发送',
        'chat_input_too_large' => '问题内容过长，请缩短问题后再发送',
        'daily_budget_exhausted' => '今日用量已达上限或有用量需核对，请联系管理员核对后再发送',
        'insufficient_points' => '帮豆不足，请查看帮豆余额后再发送',
        'execution_preflight_failed' => '配置、授权或问题已发生变化，本次未外发，预留已释放；请核对后再发送',
        'quota_day_rolled_over' => '排队期间用量日期已切换，本次未发送，预留已释放',
        'execution_record_missing' => '执行记录异常，请凭任务编号联系管理员核对',
        'worker_interrupted_usage_unknown' => '生成处理意外中断，结果和用量需核对，请勿自动重试；请联系管理员',
        'execution_interrupted_before_send' =>
          '处理意外中断，模型尚未获发送许可，模型预留已释放；不会自动重试，请凭任务编号核对。',
        'usage_review_required' => '用量需核对，请勿自动重试；请凭任务编号联系管理员',
        'usage_reconciled_no_answer' => '管理员已完成用量核对，原任务没有可恢复的回答；如需继续请明确发送新问题',
        'execution_result_unknown' => '生成结果和用量需核对，请勿自动重试；请刷新任务并联系管理员',
        'source_or_consent_unavailable' => '问题来源或授权已不可用，请核对来源和授权设置后再发送',
        'semantic_disabled' => '远端语义检索尚未开放，可取消本次语义检索选项后发送新问题',
        'semantic_result_unavailable' => '本次记忆检索未能完成；已发送部分的用量可能需管理员核对，请勿重复发送',
        'empty_provider_answer' => '生成服务没有返回可展示的回答，请凭任务编号联系管理员',
        'not_configured' => '生成服务尚未配置，请联系管理员',
        'authentication_failed' => '生成服务认证失败，请联系管理员检查配置',
        'rate_limited' => '生成服务请求过多，当前任务不会自动重新生成',
        'timeout' => '生成服务请求超时，结果和用量需核对，请勿自动重试',
        'unknown_outcome' => '生成结果和用量需核对，请勿自动重试',
        'upstream_failed' => '生成服务暂时不可用，请核对当前任务',
        'invalid_result' => '生成服务返回的结果无法使用，请联系管理员核对',
        'invalid_request' => '生成请求不符合服务要求，请联系管理员核对',
        'unsupported_capability' => '当前服务不支持所需的生成能力，请联系管理员',
        'cancelled' => '生成请求已取消',
        'streaming_unavailable' => '流式回答暂不可用，请联系管理员核对',
        'stop_requested' => '已申请停止接收，正在核对最终用量',
        'stop_requested_usage_unknown' => '已停止接收，用量仍需管理员核对；请勿重复发送',
        _ => '生成未能正常完成，请凭任务编号联系管理员核对',
      };

  String get label => switch (status) {
        'blocked' => errorCode == 'generation_not_connected'
            ? '问题已保存，回答生成尚未接通'
            : '任务受阻，暂时无法生成回答',
        'queued' => '已排队，请手动刷新查看进度',
        'running' => '正在生成回答',
        'stopping' => '停止请求已受理，等待用量收口',
        'completed' => errorCode == 'source_or_consent_unavailable'
            ? '参考资料或授权已失效，回答不可查看'
            : evidence.isEmpty
                ? '处理完成，请查看消息列表'
                : '参考资料的回答已完成',
        'failed' => '处理失败，不会自动重新生成',
        'cancelled' => '已取消',
        'unknown' => '生成结果和用量需核对，请勿自动重试；请刷新核对任务',
        _ => '任务状态无法识别，结果和用量需核对，请勿自动重试',
      };
}

class _PendingSend {
  final String content, clientId;
  final bool useKnowledge;
  final bool useCompanyProfile, useMemories;
  final bool stream, semanticMemories;
  final String skillId;
  final ConfirmedChatSources? sources;
  // 两个召回许可与正文共同冻结；重试不读取当前控件，也不读取资料正文。
  _PendingSend(
      this.content,
      this.useKnowledge,
      this.skillId,
      this.sources,
      this.useCompanyProfile,
      this.useMemories,
      this.stream,
      this.semanticMemories)
      : clientId = List.generate(16, (_) => Random.secure().nextInt(256))
            .map((n) => n.toRadixString(16).padLeft(2, '0'))
            .join();
}

/// 令牌只是保守的会话边界，不解析或信任其中的用户声明。
/// 令牌轮换或切换服务地址时放弃本地重试意图，后续只恢复服务端任务。
class _PendingScope {
  final String? token;
  final String endpoint;
  final drafts = <String, _PendingSend>{};
  _PendingScope(Repository repository)
      : token = repository.api.token,
        endpoint = repository.api.dio.options.baseUrl;
  bool matches(Repository repository) =>
      token == repository.api.token &&
      endpoint == repository.api.dio.options.baseUrl;
}

/// 负责发送意图、幂等恢复和任务状态；View 只呈现并转发用户操作。
/// 服务端原子保存用户消息与任务，本模型绝不先调用旧 messages 写接口。
/// 只有 Web 前台接收允许有界只读重连，所有写入均来自明确点击。
class ChatRunModel extends ChangeNotifier {
  final Repository repository;
  final String conversationId;

  // 仅同一登录会话共享未确认意图；不写磁盘，也不自动补发。
  // 决策入口随 Shell 退出销毁时调用 clearPending，清除私有正文。
  static final _pending = Expando<_PendingScope>();
  late final _PendingScope _scope = _scopeFor(repository);
  Map<String, _PendingSend> get _drafts => _scope.drafts;

  static _PendingScope _scopeFor(Repository repository) {
    final previous = _pending[repository];
    if (previous != null && previous.matches(repository)) return previous;
    previous?.drafts.clear();
    final scope = _PendingScope(repository);
    _pending[repository] = scope;
    return scope;
  }

  /// 由决策入口生命周期调用；清空已有 scope，而非仅移除索引，
  /// 使仍持有引用的旧页面和在途请求也无法恢复或重发正文。
  static void clearPending(Repository repository) {
    _pending[repository]?.drafts.clear();
    _pending[repository] = null;
  }

  bool get _sessionValid {
    if (_scope.matches(repository) && identical(_pending[repository], _scope)) {
      return true;
    }
    _scope.drafts.clear();
    runs = [];
    ready = false;
    return false;
  }

  List<ChatRun> runs = [];
  ChatSourceSettings _sourceSettings = const ChatSourceSettings();
  ChatSourceSettings get sourceSettings =>
      sessionActive ? _sourceSettings : const ChatSourceSettings();
  // 中断属于具体任务。其他任务的正常回执不能清除此提示；
  // 反过来，续读成功也不能覆盖新提交失败或表单校验提示。
  final _interrupted = <String>{};
  String? _operationError;
  String? get error => _operationError ??
      (_interrupted.isEmpty ? null : '实时接收中断，请刷新此任务或继续接收；不会重新生成。');
  set error(String? value) => _operationError = value;
  bool busy = false, ready = false, _closed = false;
  bool streamingAvailable = false;
  bool semanticAvailable = false;
  final _receivers = <String, CancelToken>{};
  final bool reconnect;
  ChatRunModel(this.repository, this.conversationId,
      {this.reconnect = kIsWeb}) {
    // 立即捕获所属会话，避免首次访问推迟到退出登录之后。
    _scope;
    repository.api.sessionChanges?.addListener(_sessionChanged);
  }

  void _sessionChanged() {
    if (sessionActive) return;
    _stopAll();
    _signal();
  }

  void _stopAll() {
    for (final receiver in _receivers.values) {
      receiver.cancel();
    }
    _receivers.clear();
  }

  /// 页面后续读取消息前也核对会话边界，避免旧登录的回调继续查询。
  bool get sessionActive => !_closed && _sessionValid;
  bool get hasPending => _sessionValid && _drafts.containsKey(conversationId);
  String? get pendingContent =>
      _sessionValid ? _drafts[conversationId]?.content : null;
  bool get canSend => _sessionValid && ready && !busy && !hasPending;

  Future<void> loadCapabilities() async {
    try {
      final value = await repository.get('/chat-capabilities');
      if (sessionActive) {
        streamingAvailable = value is Map && value['stream'] == true;
        semanticAvailable = value is Map && value['semantic_memories'] == true;
      }
    } catch (_) {
      if (sessionActive) {
        streamingAvailable = false;
        semanticAvailable = false;
      }
    }
    if (sessionActive) {
      for (final run in runs.toList()) {
        follow(run);
      }
      _signal();
    }
  }

  /// 有界接收当前任务；断线后只查询原任务，不生成补偿 POST。
  /// 再次进入页面或点击“继续接收”时从当前版本继续，退出页面即关闭连接。
  Future<void> follow(ChatRun run) async {
    if (!streamingAvailable ||
        !sessionActive ||
        _receivers.containsKey(run.id) ||
        !run.receiving) {
      return;
    }
    var cancel = CancelToken();
    _receivers[run.id] = cancel;
    bool current() => sessionActive && identical(_receivers[run.id], cancel);
    try {
      // 一轮最多四次 GET（包括服务端正常的 20 秒封口）；手动继续从最新版本开始。
      // 每次请求独立取消，退避期间仍保留槽位，重复点击不会创建并行连接。
      for (var attempt = 0; current(); attempt++) {
        final latest = _find(run.id) ?? run;
        if (!latest.receiving) return;
        try {
          await for (final value
              in repository.api.watchChat(run.id, latest.version, cancel)) {
            if (!current() || cancel.isCancelled) return;
            final old = _find(run.id);
            // SSE 是累计快照，不追加字符串。同版本重放不能恢复已被抑制的内容，
            // 但资料撤权可在不加版本时清空正文、来源或授权状态，必须允许覆盖。
            if (reconnect &&
                old != null &&
                (value['version'] < old.version ||
                    (value['version'] == old.version &&
                        value['answer'] != null))) {
              continue;
            }
            _accept(value);
            _signal();
          }
        } on ChatStreamDisconnected {
          if (!reconnect || attempt >= 3) rethrow;
        }
        if (!current() || cancel.isCancelled) return;
        if (!reconnect) {
          _accept(await repository.get('/chat-runs/${run.id}'));
          return;
        }
        if (_find(run.id)?.receiving != true) return;
        if (attempt >= 3) throw ChatStreamDisconnected();
        cancel.cancel();
        await Future<void>.delayed(Duration(milliseconds: 300 << attempt));
        if (!current()) return;
        _receivers[run.id] = cancel = CancelToken();
      }
    } catch (_) {
      if (current() && !cancel.isCancelled) {
        _hide(run.id);
        _interrupted.add(run.id);
      }
    } finally {
      cancel.cancel();
      if (identical(_receivers[run.id], cancel)) _receivers.remove(run.id);
      _signal();
    }
  }

  ChatRun? _find(String id) => runs.where((item) => item.id == id).firstOrNull;

  void _hide(String id) {
    runs = [
      for (final item in runs) item.id == id ? item.withoutContent() : item
    ];
  }

  void _signal() {
    if (!_closed) notifyListeners();
  }

  /// 能力探测与任务恢复独立。旧服务或网络异常不阻断普通对话，
  /// 也不能把上一次登录的能力带进当前会话。
  Future<void> loadSourceSettings() async {
    if (!sessionActive) return;
    var settings = const ChatSourceSettings();
    try {
      settings = ChatSourceSettings.fromJson(
          await repository.get('/chat-sources/settings'));
    } catch (_) {
      // 无有效能力回执时关闭所有外部选项。
    }
    if (!sessionActive) return;
    _sourceSettings = settings;
    _signal();
  }

  static const documentPageSize = 20;

  Future<ChatSourceDocumentsPage?> loadSourceDocuments(int offset) async {
    if (!sourceSettings.document) return null;
    final dynamic data;
    try {
      data = await repository.get('/files', {
        'kind': 'ready',
        'offset': offset,
        'limit': documentPageSize,
      });
    } on ApiFailure {
      // 仓储在换号后会拒收旧请求。选择器已失效时忽略迟到回执，
      // 当前会话的网络、权限及格式错误仍需展示给用户。
      if (!sessionActive || !repository.sessionValid) return null;
      rethrow;
    }
    if (!sourceSettings.document) return null;
    if (data is! List && (data is! Map || data['items'] is! List)) {
      throw ApiFailure('文件列表响应格式不正确');
    }
    final files = rows(data);
    final total = data is Map ? data['total'] : null;
    return ChatSourceDocumentsPage(
      files.map(ChatSourceDocument.fromFile).nonNulls.toList(),
      hasNext: total is int
          ? offset + documentPageSize < total
          : files.length == documentPageSize,
    );
  }

  void _accept(dynamic data) {
    if (!sessionActive) return;
    var run = ChatRun(Map<String, dynamic>.from(data as Map));
    final old = _find(run.id);
    if (old != null && old.version > run.version) return;
    _interrupted.remove(run.id);
    if (reconnect &&
        (run.status == 'stopping' ||
            run.status == 'cancelled' ||
            run.errorCode == 'source_or_consent_unavailable')) {
      run = run.withoutContent();
    }
    runs = [
      for (final r in runs)
        if (r.id != run.id) r,
      run
    ];
  }

  /// 进入会话与手动恢复只读任务列表；没有回执不代表提交未落库。
  /// 使用新版 chat-runs 路径，避免命中旧版 /runs 的 TaskInput 契约。
  Future<void> recover() => _perform(() async {
        final data =
            await repository.get('/conversations/$conversationId/chat-runs');
        if (!sessionActive) return;
        for (final row in rows(data)) {
          _accept(row);
        }
        ready = true;
        for (final run in runs.toList()) {
          unawaited(follow(run));
        }
      });

  /// 每个新意图生成一次随机 client_id。失败后锁住新发送，避免编辑正文
  /// 触发另一份任务；显式重试绑定原正文、原 ID 和已确认的外部选项。
  Future<bool> send(String content,
      {bool useKnowledge = false,
      bool useCompanyProfile = false,
      bool useMemories = false,
      bool semanticMemories = false,
      String skillId = 'general',
      ConfirmedChatSources? sources}) async {
    if (!canSend || _closed) return false;
    content = content.trim();
    if (content.isEmpty || content.runes.length > 20000) {
      error = '请输入 1 至 20000 字的问题';
      _signal();
      return false;
    }
    if (sources != null && !sourceSettings.allows(sources)) {
      error = chatSourceError('external_sources_unavailable');
      _signal();
      return false;
    }
    if (semanticMemories && (!useMemories || !semanticAvailable)) {
      error = "语义检索暂不可用，请刷新能力后重新选择";
      _signal();
      return false;
    }
    _drafts[conversationId] = _PendingSend(
        content,
        useKnowledge,
        skillId,
        sources,
        useCompanyProfile,
        useMemories,
        streamingAvailable,
        semanticMemories);
    return retrySend();
  }

  Future<bool> retrySend() async {
    if (busy || _closed || !hasPending) return false;
    var accepted = false;
    await _perform(() async {
      final pending = _drafts[conversationId]!;
      final data = await repository
          .write('POST', '/conversations/$conversationId/chat-runs', {
        'content': pending.content,
        'client_id': pending.clientId,
        if (pending.useKnowledge) 'use_knowledge': true,
        // 不选时省略字段，保持旧请求形状及原有幂等语义。
        if (pending.useCompanyProfile) 'use_company_profile': true,
        if (pending.useMemories) 'use_memories': true,
        if (pending.semanticMemories) 'semantic_memories': true,
        if (pending.stream) 'stream': true,
        if (pending.skillId != 'general') 'skill_id': pending.skillId,
        if (pending.sources case final sources?) 'sources': sources.toJson(),
      });
      if (!sessionActive) return;
      _accept(data);
      _drafts.remove(conversationId);
      accepted = true;
      unawaited(follow(ChatRun(Map<String, dynamic>.from(data as Map))));
    }, sending: true);
    return accepted;
  }

  /// 刷新永远查询同一 run，不创建新任务；终态也允许核对快照。
  Future<void> refresh(ChatRun run) => _perform(() async {
        _accept(await repository.get('/chat-runs/${run.id}'));
      });

  /// blocked/queued 直接取消；running 提交停止意图，不承诺上游未计费。
  /// 取消的最终状态以服务端回执为准；409 等失败保留原状态供用户查询。
  Future<void> cancel(ChatRun run) async {
    if (!run.canCancel) return;
    await _perform(() async {
      if (reconnect) {
        // 停止接收先撤销本页读取权，不能等停止回执期间再接收迟到的正文。
        _receivers.remove(run.id)?.cancel();
        _hide(run.id);
        _signal();
      }
      _accept(
          await repository.write('POST', '/chat-runs/${run.id}/cancel', {}));
    });
  }

  Future<void> _perform(Future<void> Function() action,
      {bool sending = false}) async {
    if (busy || _closed || !_sessionValid) return;
    busy = true;
    error = null;
    _signal();
    try {
      await action();
    } catch (failure) {
      if (!sessionActive) return;
      final sourceReason =
          failure is ApiFailure ? chatSourceError(failure.code) : null;
      error = sending
          ? '${sourceReason == null ? '' : '$sourceReason\n'}发送结果未确认。请先刷新消息和任务；如需重试，将使用原正文及同一请求编号。'
          : sourceReason ?? '读取或更新任务失败，请手动刷新核对。';
    } finally {
      busy = false;
      _signal();
    }
  }

  @override
  void dispose() {
    _closed = true;
    repository.api.sessionChanges?.removeListener(_sessionChanged);
    _stopAll();
    super.dispose();
  }
}
