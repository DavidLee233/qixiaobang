import '../../core/api.dart';
import '../../core/resource.dart';
import 'document_import_preview.dart';
import 'long_ocr_task.dart';

export 'document_import_preview.dart' hide documentUuid;

/// 一次明确确认的不可变意图；仅保留页面内存，不写草稿或安全存储。
/// 重试复用全部原字段，由服务器以 file/scope/fingerprint/title 去重。
class DocumentImportIntent {
  final DocumentImportPreview preview;
  final String title, scope;
  const DocumentImportIntent(this.preview, this.title, this.scope);

  bool get valid =>
      preview.importable &&
      title == title.trim() &&
      title.isNotEmpty &&
      !title.contains('\u0000') &&
      title.runes.length <= 120 &&
      const ['private', 'company'].contains(scope);

  Json get body => {
        'file_id': preview.fileId,
        'source_version': preview.sourceVersion,
        'parser_version': preview.parserVersion,
        'preview_fingerprint': preview.fingerprint,
        'title': title,
        'scope': scope,
        'confirmed': true,
      };
}

/// Page → Model → 本仓储 → 既有 Repository。没有正文替换参数、自动重放或
/// 客户端解析、OCR 或第三方调用。普通预览只接受约定的本地解析器入库。
/// 原定位和服务器指纹原样保留，企业权限逐次鉴权。
/// 冻结 API、令牌、稳定身份和地址；发现变化后永久关闭，恢复原值也不复用。
/// 每次请求前后重验，防止旧请求向新身份交付正文和回执。
/// 同步 OCR 仅本地识别。长件核对按用户选定的任务、服务主机和解析器取回，
/// 不因新建选项变化切换服务，也不通过预览重新发起识别。
class DocumentImportRepository {
  final Repository repository;
  final String fileId;
  final bool ocr;
  // 文件列表提供后缀对应的预期格式。没有文件名的普通预览仍按返回版本判断。
  final DocumentPreviewKind? expectedKind;
  final String? longJobId, externalHost;
  // 仅核对对象身份。模型清理失效预览后，仓储不得继续持有完整正文。
  WeakReference<DocumentImportPreview>? _reviewed;
  DateTime? _expires;
  final String? _token, _identity;
  final String _endpoint;
  bool _closed = false;

  DocumentImportRepository(this.repository, this.fileId,
      {this.ocr = false, this.longJobId, this.externalHost, this.expectedKind})
      : _token = repository.api.token,
        _identity = repository.api.recordingIdentity,
        _endpoint = repository.api.dio.options.baseUrl;

  bool get active {
    if (expired ||
        repository.api.token != _token ||
        repository.api.recordingIdentity != _identity ||
        repository.api.dio.options.baseUrl != _endpoint) {
      close();
    }
    return !_closed;
  }

  bool get expired => _expires != null && !DateTime.now().isBefore(_expires!);

  void _guard() {
    if (!active) throw ApiFailure('身份或服务地址已变化，请返回后重新打开预览。');
  }

  Future<DocumentImportPreview> preview() async {
    _guard();
    if (externalHost != null && (!ocr || longJobId == null) ||
        expectedKind != null &&
            expectedKind != DocumentPreviewKind.document &&
            (ocr || longJobId != null)) {
      throw const FormatException('Invalid external OCR mode');
    }
    _reviewed = null;
    if (longJobId != null) {
      // 只读回明确选择的已完成任务，不重发识别或切换到同一原件的新任务。
      final value = await repository.get('/document-ocr-jobs/$fileId');
      _guard();
      final receipt = LongOcrTask.parseReceipt(value, fileId);
      final task = receipt.task;
      if (!ocr ||
          task == null ||
          task.id != longJobId ||
          task.externalHost != externalHost ||
          task.status != 'ready') {
        throw ApiFailure('识别结果已变化，请返回任务页刷新。');
      }
      _expires = task.expires;
      _guard();
      // 只接受本仓储刚核对的完整预览。另一任务即使文件、解析器相同，
      // 也不能借用当前任务的入库地址提交其确认意图。
      final preview = receipt.preview!;
      _reviewed = WeakReference(preview);
      return preview;
    }
    // 沿用 Api 默认 30 秒接收超时，覆盖服务端 25 秒本地识别预算。
    // 不改共享 Dio 配置，以免影响其他页面；普通文本请求保持旧契约。
    final value = await repository.write('POST', '/document-previews', {
      'file_id': fileId,
      'confirmed': true,
      if (ocr) 'mode': 'ocr',
      if (expectedKind == DocumentPreviewKind.workbook) 'mode': 'text',
    });
    _guard();
    final preview = DocumentImportPreview.parse(value, fileId, ocr: ocr);
    if (expectedKind != null && expectedKind != preview.kind) {
      throw const FormatException('Unexpected document type');
    }
    if (preview.tableRows != null) _reviewed = WeakReference(preview);
    return preview;
  }

  /// 仅提交来源与预览凭据。同步请求重验解析，异步请求核对已有完整草稿。
  /// 超时或坏回执不能证明失败，调用方保留原意图供本人显式同内容重试。
  Future<Json> importDocument(DocumentImportIntent intent) async {
    _guard();
    final table = intent.preview.tableRows != null;
    if (!intent.valid ||
        intent.preview.fileId != fileId ||
        intent.preview.ocr != ocr ||
        (expectedKind != null && expectedKind != intent.preview.kind) ||
        (table && !identical(_reviewed?.target, intent.preview)) ||
        (longJobId != null &&
            (!ocr || !identical(_reviewed?.target, intent.preview))) ||
        (longJobId == null &&
            (externalHost != null ||
                ocr && intent.preview.parserVersion != documentOcrParser))) {
      throw const FormatException('Invalid document import intent');
    }
    final value = Repository.normalize(await repository.write(
        'POST',
        longJobId == null
            ? '/document-previews/import'
            : '/document-ocr-jobs/$longJobId/import',
        intent.body));
    _guard();
    if (value is! Map ||
        value['id'] is! String ||
        (value['id'] as String).length != 36 ||
        !documentUuid.hasMatch(value['id'] as String) ||
        value['version'] is! int ||
        (value['version'] as int) < 1 ||
        value['content'] is! String ||
        (value['content'] as String).trim().isEmpty ||
        // 回执必须覆盖本人核对过的所有原始 JSON 行，包括末行。少行或改写
        // 视为结果未知，不声称未写入，也不自动重投。请求仍只提交指纹等元数据。
        table &&
            value['content'] !=
                intent.preview.blocks.map((b) => b['content']).join('\n') ||
        value['title'] != intent.title ||
        value['scope'] != intent.scope) {
      throw const FormatException('Invalid document import receipt');
    }
    // 回执只保留展示所需字段，不重复缓存完整 DocumentView 正文。
    return Map.unmodifiable({
      'id': value['id'],
      'version': value['version'],
      'title': value['title'],
      'scope': value['scope'],
    });
  }

  void close() {
    _closed = true;
    _reviewed = null;
  }
}
