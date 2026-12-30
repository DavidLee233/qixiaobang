import 'dart:async';

import 'package:flutter/foundation.dart';

import '../../core/api.dart';
import 'document_import_repository.dart';

/// 管理预览、确认、单次提交和未知结果，不持久化正文、凭据或确认意图。
/// 409 清旧凭据要求重预览；未知结果冻结原意图，只允许本人同内容重试。
/// 并发点击、过期对话框与释放后的响应都不能产生新的写入或回填。
class DocumentImportModel extends ChangeNotifier {
  String? _parseMessage(Object failure, {bool loading = false}) {
    if (repository.ocr) return null;
    final kind = repository.expectedKind ?? _preview?.kind;
    final workbook = kind == DocumentPreviewKind.workbook;
    final table = kind == DocumentPreviewKind.table;
    if (loading && failure is FormatException && workbook) {
      return '工作簿预览不完整或格式无效，无法入库。请核对工作表名称、表序、行号和表头后重新预览。';
    }
    if (loading && failure is FormatException && table) {
      return '表格预览不完整或格式无效，无法入库。请核对逻辑行号、表头和各行字段后重新预览。';
    }
    if (failure is! ApiFailure ||
        failure.status != 422 ||
        failure.code != 'DOCUMENT_PARSE_REJECTED') {
      return null;
    }
    if (workbook) {
      return '工作簿无法完整解析。请检查文件是否损坏，确认没有隐藏工作表、隐藏行列、公式、合并单元格、宏、外链和错误值。\n'
          '须有 1–16 张可见工作表。每张表首行为 2–64 列，表头非空且不重复。数据从第 2 行连续排列，每张表至少 1 条。\n'
          '整本共 1–2048 条，源文件不超过 1 MiB，正文含换行不超过 200 KiB。';
    }
    return table
        ? '表格无法完整解析。请使用 UTF-8（可带 BOM），CSV 用逗号、TSV 用制表符分隔。'
            '请检查引号、各行列数和表头（2–64 列，名称非空且不重复）。'
            '数据须为 1–2048 条，源文件不超过 1 MiB，JSON 行正文不超过 200 KiB。'
        : '文件无法完整解析，请检查格式、编码和大小后重新预览。';
  }

  /// 只展示本地白名单文案，不把后台异常、路径、原文或供应商文本交给 UI。
  /// 状态码也必须匹配契约；未知响应仍走未知结果流程，不能声称已失败。
  static const _ocrErrors = {
    'ocr_runtime_unavailable': (503, '本地 OCR 组件或资源限制未就绪，请联系管理员更新服务。'),
    'ocr_busy': (503, '本地 OCR 识别繁忙，请稍后手动重试。'),
    'ocr_timeout': (422, '本地 OCR 识别超时，未保存结果；请拆分文件后手动重试。'),
    'ocr_limit_exceeded': (422, '文件超过 OCR 最多4页或识别资源限制，请拆分文件；不会截断或部分入库。'),
    'ocr_no_text': (422, 'OCR 未识别到完整文字，未返回部分结果；请核对所有页面。'),
    'ocr_low_confidence': (422, 'OCR 识别可信度不足，未返回部分结果；请提供更清晰的中英印刷体文件。'),
    'ocr_invalid': (422, '文件无法完整进行本地 OCR 识别，请核对文件是否损坏或受支持。'),
  };

  String? _ocrMessage(Object failure) {
    if (failure is! ApiFailure) return null;
    // 长件的预览与入库只读取既有草稿，不能套用同步入口的四页或本地重试提示。
    if (repository.longJobId != null) {
      if (failure.status == 409 && failure.code == 'ocr_route_changed') {
        return '外部识别服务配置已变化，请返回任务页刷新并重新核对。';
      }
      return null;
    }
    final entry = _ocrErrors[failure.code];
    return entry != null && entry.$1 == failure.status ? entry.$2 : null;
  }

  final DocumentImportRepository repository;
  DocumentImportPreview? _preview;
  DocumentImportIntent? _attempt;
  Json? _receipt;
  String? error;
  bool busy = false, requiresPreview = false;
  bool _closed = false, _invalid = false;
  int _generation = 0;
  late final Timer _identityWatch;

  DocumentImportModel(this.repository) {
    // Api 的会话字段没有通知端口；存活期间主动观察首次变化并永久失效。
    // 用户操作和异步边界也同步检查，不依赖 UI 下一次重建才清理正文。
    _identityWatch = Timer.periodic(const Duration(milliseconds: 200), (_) {
      active;
    });
  }

  bool get active {
    if (_closed || _invalid) return false;
    if (!repository.active) {
      _invalid = true;
      _generation++;
      _preview = null;
      _receipt = null;
      _attempt = null;
      error = null;
      busy = false;
      _identityWatch.cancel();
      // active 也可能在 Widget.build 或异步回执中首次发现变化。延后通知
      // 避免构建期间 setState，并保证原页面和已打开的确认框一起清空。
      scheduleMicrotask(() {
        if (!_closed) notifyListeners();
      });
      return false;
    }
    return true;
  }

  DocumentImportPreview? get preview => active ? _preview : null;
  Json? get receipt => active ? _receipt : null;
  DocumentImportIntent? get attempt => active ? _attempt : null;
  bool get canLoad => active && !busy && _attempt == null && _receipt == null;
  bool get canImport =>
      active && !busy && _receipt == null && _preview?.importable == true;

  bool _current(int generation) => active && generation == _generation;

  Future<void> load() async {
    if (!canLoad) return;
    final generation = ++_generation;
    _preview = null;
    error = null;
    requiresPreview = false;
    busy = true;
    notifyListeners();
    try {
      final result = await repository.preview();
      if (_current(generation)) _preview = result;
    } catch (failure) {
      if (_current(generation)) {
        if (failure is ApiFailure && failure.status == 401) {
          repository.close();
          active;
          return;
        }
        // 仅识别产品约定的固定PDF错误码，不回显异常/供应商正文；没有文字
        // 或资源限制不应误导用户反复检查网络，也不能转发到第三方重试。
        const pdfErrors = {
          'pdf_password_protected': '暂不支持加密 PDF，请提供已授权的未加密副本。',
          'pdf_page_without_text':
              'PDF 含未提取到文字的页面，未返回部分结果；请核对扫描页或空白页，不会自动 OCR。',
          'pdf_limit_exceeded': 'PDF 超过80页、2048段或200 KiB正文等解析限制，请拆分文件后重试。',
          'pdf_invalid': 'PDF 无法完整解析，请核对文件是否损坏或文字编码是否受支持。',
          'pdf_runtime_unavailable': '本地 PDF 解析组件或资源限制未就绪，请联系管理员更新服务。',
          'pdf_timeout': 'PDF 本地解析超时，未保存结果；请拆分文件后重试。',
          'pdf_busy': '本地 PDF 解析繁忙，请稍后手动重试。',
        };
        error = _parseMessage(failure, loading: true) ??
            _ocrMessage(failure) ??
            (repository.longJobId != null
                ? '未能核对完整识别草稿，请返回任务页刷新进度。'
                : failure is ApiFailure
                    ? pdfErrors[failure.code] ?? '预览未完成，请检查连接后重试。'
                    : '预览未完成，请检查连接后重试。');
      }
    } finally {
      if (_current(generation)) {
        busy = false;
      }
      if (!_closed) notifyListeners();
    }
  }

  /// 对话框展示冻结的标题/范围；取消不提交，期间重预览使旧确认过期。
  DocumentImportIntent? prepare(String title, String scope) {
    if (!canImport) return null;
    if (_attempt != null) return _attempt;
    final intent = DocumentImportIntent(_preview!, title.trim(), scope);
    if (!intent.valid) {
      error = '请填写 1 至 120 字的标题，并选择可见范围。';
      notifyListeners();
      return null;
    }
    return intent;
  }

  Future<void> submit(DocumentImportIntent intent,
      {required bool confirmed}) async {
    if (!confirmed ||
        !canImport ||
        !intent.valid ||
        !identical(intent.preview, _preview) ||
        (_attempt != null && !identical(_attempt, intent))) {
      return;
    }
    final generation = ++_generation;
    _attempt = intent;
    busy = true;
    error = null;
    notifyListeners();
    try {
      final result = await repository.importDocument(intent);
      if (_current(generation)) {
        _receipt = result;
        _attempt = null;
      }
    } catch (failure) {
      if (_current(generation)) {
        if (failure is ApiFailure && failure.status == 401) {
          repository.close();
          active;
        } else if ((_ocrMessage(failure) ?? _parseMessage(failure))
            case final message?) {
          // 仅明确的业务拒绝可清除旧意图并要求重新预览。坏回执属于结果未知。
          _preview = null;
          _attempt = null;
          requiresPreview = true;
          error = message;
        } else if (failure is ApiFailure && failure.status == 409) {
          _preview = null;
          _attempt = null;
          requiresPreview = true;
          error = failure.code == 'document_already_imported'
              ? '该文件已有入库记录，原材料可能已被编辑、停用或删除。请到知识库核对，'
                  '不会重建或复活材料；重新预览仍需再次确认。'
              : '文件或解析结果已变化，请重新预览并确认后入库。';
        } else if (failure is ApiFailure && failure.status == 403) {
          _attempt = null;
          error = '无权加入所选范围；企业共享仅限企业管理员。可改为仅本人后重新确认。';
        } else if (failure is ApiFailure &&
            const [400, 404, 410, 413, 415, 422].contains(failure.status)) {
          _preview = null;
          _attempt = null;
          requiresPreview = true;
          error = '来源不可用或不符合要求，请核对文件后重新预览。';
        } else {
          // 不回显可能包含正文/凭据的原始异常，未知结果绝不自动重投。
          error = '入库结果未知，未自动重投。可先到知识库核对，或显式重试相同内容；'
              '相同文件、范围、指纹和标题由服务器去重。';
        }
      }
    } finally {
      if (_current(generation)) {
        busy = false;
      }
      if (!_closed) notifyListeners();
    }
  }

  /// Widget 参数/API 实例变化也永久失效，不在原 State 中绑定新身份。
  void invalidate() {
    repository.close();
    // active 同步清空私有状态，并以微任务统一通知页面和确认框。
    // didUpdateWidget 也会调用本方法，不能在其构建期间同步通知其他路由。
    active;
  }

  @override
  void dispose() {
    _closed = true;
    _generation++;
    _identityWatch.cancel();
    repository.close();
    _preview = null;
    _attempt = null;
    _receipt = null;
    super.dispose();
  }
}
