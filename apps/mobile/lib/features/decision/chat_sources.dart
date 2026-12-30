// 用户只确认平台登记的代号和收件人摘要；真实端点和密钥由服务端解析。
typedef SourceRecipient = ({String id, String stamp});

SourceRecipient? _recipient(dynamic raw) {
  if (raw is! Map || raw['id'] is! String || raw['stamp'] is! String) {
    return null;
  }
  final id = raw['id'] as String;
  final stamp = raw['stamp'] as String;
  if (!RegExp(r'^[a-z][a-z0-9-]{0,31}$').hasMatch(id) ||
      !RegExp(r'^[0-9a-f]{64}$').hasMatch(stamp)) {
    return null;
  }
  return (id: id, stamp: stamp);
}

class ChatSourceSettings {
  final bool search, web, document;
  final SourceRecipient? searchRecipient, documentRecipient;
  const ChatSourceSettings(
      {this.search = false,
      this.web = false,
      this.document = false,
      this.searchRecipient,
      this.documentRecipient});

  factory ChatSourceSettings.fromJson(dynamic data) {
    // 旧服务、缺字段或类型不符都视为未取得有效能力声明。
    if (data is! Map ||
        data['search'] is! bool ||
        data['web'] is! bool ||
        data['document'] is! bool) {
      return const ChatSourceSettings();
    }
    final search = _recipient(data['search_recipient']);
    final document = _recipient(data['document_recipient']);
    // 不把损坏的接收方提示当成内置服务来取得用户确认。
    if ((data.containsKey('search_recipient') && search == null) ||
        (data.containsKey('document_recipient') && document == null)) {
      return const ChatSourceSettings();
    }
    return ChatSourceSettings(
      searchRecipient: search,
      documentRecipient: document,
      search: data['search'] as bool,
      web: data['search'] == true && data['web'] == true,
      document: data['document'] as bool,
    );
  }

  bool get available => search || document;

  bool allows(ConfirmedChatSources sources) =>
      (sources.publicQuery == null ||
          (search && sources.searchRecipient == searchRecipient)) &&
      (!sources.readWeb || web) &&
      (sources.document == null ||
          (document && sources.documentRecipient == documentRecipient));
}

class ChatSourceDocument {
  final String id, name;
  const ChatSourceDocument._(this.id, this.name);

  static ChatSourceDocument? fromFile(Map<String, dynamic> row) {
    final id = row['id'];
    final name = row['name'];
    final size = row['size_bytes'];
    // /files 已按登录主体隔离；这里只进一步筛选可选类型。服务端提交时复核权属和状态。
    if (row['state'] != 'ready' ||
        row['purpose'] != 'document' ||
        id is! String ||
        id.trim().isEmpty ||
        name is! String ||
        (size is int && (size <= 0 || size > 10 * 1024 * 1024)) ||
        !name.toLowerCase().endsWith('.pdf')) {
      return null;
    }
    return ChatSourceDocument._(id, name);
  }
}

class ChatSourceDocumentsPage {
  final List<ChatSourceDocument> documents;
  final bool hasNext;
  const ChatSourceDocumentsPage(this.documents, {required this.hasNext});
}

/// 用户确认后的不可变快照；重试只序列化这份快照，不从正文或控件重新取值。
class ConfirmedChatSources {
  final String? publicQuery;
  final bool readWeb;
  final ChatSourceDocument? document;
  final SourceRecipient? searchRecipient, documentRecipient;
  const ConfirmedChatSources._(this.publicQuery, this.readWeb, this.document,
      this.searchRecipient, this.documentRecipient);

  static ConfirmedChatSources? fromConfirmation({
    required String keywords,
    required bool readWeb,
    required ChatSourceDocument? document,
    ChatSourceSettings settings = const ChatSourceSettings(),
  }) {
    final query = keywords.trim();
    if ((query.isEmpty && (document == null || readWeb)) ||
        invalidKeywords(keywords)) {
      return null;
    }
    return ConfirmedChatSources._(
        query.isEmpty ? null : query,
        readWeb,
        document,
        query.isEmpty ? null : settings.searchRecipient,
        document == null ? null : settings.documentRecipient);
  }

  static bool containsWebAddress(String query) =>
      RegExp(r'://|\bwww\.|\b[^\s/]+\.[a-z]{2,}/', caseSensitive: false)
          .hasMatch(query);

  static bool invalidKeywords(String text) =>
      text.trim().runes.length > 160 ||
      RegExp(r'[:：][/／]{2}|@|[\x00-\x1f\x7f]').hasMatch(text) ||
      containsWebAddress(text);

  Map<String, dynamic> toJson() => {
        'public_query': publicQuery,
        'read_web': readWeb,
        'document_id': document?.id,
        if (searchRecipient case final recipient?)
          'search_recipient': {'id': recipient.id, 'stamp': recipient.stamp},
        if (documentRecipient case final recipient?)
          'document_recipient': {'id': recipient.id, 'stamp': recipient.stamp},
        'confirm_external': true,
      };
}

class ChatSourceStatus {
  final String? search, web, document;
  ChatSourceStatus(Map data)
      : search = _text(data['search']),
        web = _text(data['web']),
        document = _text(data['document']);

  List<String> get labels => [
        if (switch (search) {
          'pending' => '公开搜索：等待搜索',
          'completed' => '公开搜索：已返回搜索摘要',
          'no_results' => '公开搜索：未找到结果',
          'failed' => '公开搜索：搜索失败',
          'stopped' => '公开搜索：本次已停止',
          _ => null,
        }
            case final String label)
          label,
        if (switch (web) {
          'pending' => '网页读取：等待读取',
          'read' => '网页读取：已读取命中网页',
          'summary_only' => '网页读取：未取得网页正文',
          'stopped' => '网页读取：本次已停止',
          _ => null,
        }
            case final String label)
          label,
        if (switch (document) {
          'pending' => 'PDF：等待解析',
          'processing' => 'PDF：正在解析',
          'parsed' => 'PDF：已解析',
          'failed' => 'PDF：解析失败',
          'stopped' => 'PDF：本次已停止等待解析',
          _ => null,
        }
            case final String label)
          label,
      ];
}

String? _text(dynamic value) =>
    value is String && value.isNotEmpty ? value : null;

String chatEvidenceLabel(Map<String, dynamic> evidence) {
  final kind = switch (evidence['kind']) {
    'search' => '搜索摘要',
    'web' => '已读取网页',
    'document' => 'PDF',
    'knowledge' => '知识库',
    'company_profile' => '已发布企业档案',
    'memory' => '已确认记忆',
    _ => null,
  };
  final locator = _text(evidence['locator']);
  return [
    _text(evidence['label']),
    kind,
    _text(evidence['title']),
    if (locator != null)
      evidence['kind'] == 'document' ? '位置：$locator' : locator,
    _text(evidence['url']),
    if (_text(evidence['fetched_at']) case final String time) '获取时间：$time',
  ].nonNulls.join(' · ');
}

String? chatSourceError(String? code) => switch (code) {
      'external_sources_unavailable' => '外部资料暂不可用或接收方已变化，请重新打开对话并确认接收方。',
      'document_unavailable' => '所选 PDF 已不可用，请核对本人文件是否仍为就绪状态。',
      'external_sources_failed' => '外部资料处理未完成，请刷新查看各来源状态。',
      'external_sources_interrupted' => '外部资料处理意外中断。请凭任务编号核对，避免重复提交。',
      'external_sources_budget_exhausted' => '今日外部资料处理已达上限，请改用已有资料或稍后再试。',
      'external_sources_busy' => '外部资料服务正在忙，请稍后再试或改用已有资料。',
      'external_sources_duplicate' => '本次资料请求已处理过，请查看任务记录，避免重复提交。',
      'document_submission_unknown' => 'PDF 提交结果待核对，请刷新任务并联系管理员，避免重新提交。',
      'external_sources_preflight_failed' => '外部资料未通过提交前检查，请核对功能权限和所选 PDF。',
      _ => null,
    };
