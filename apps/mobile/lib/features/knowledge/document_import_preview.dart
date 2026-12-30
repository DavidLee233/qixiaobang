import 'dart:convert';

import 'package:flutter/foundation.dart' show listEquals;

import '../../core/api.dart';

final documentUuid =
    RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$');
final _digest = RegExp(r'^[0-9a-f]{64}$');
final _invalidOcrText = RegExp(r'[\x00-\x1f\x7f\ufffd]');
final _invalidCell = RegExp(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]');
final _invalidHeader = RegExp(r'[\x00-\x1f\x7f\ufeff]');
const documentOcrParser = 'local-pdf-ocr-ppocr-v1';
const externalLongOcrParser = 'external-pdf-ocr-async-v1';
const longOcrParser = 'local-pdf-ocr-ppocr-async-v1';
const documentTableParser = 'local-table-v1';
const documentWorkbookParser = 'local-xlsx-v1';

/// 文件入口冻结预期格式。即使两种表格共用文字接口，也不能互换解析器。
enum DocumentPreviewKind { document, table, workbook }

/// start 是整本原始块中的零基偏移。分页始终在一张表内进行，展示的行号
/// 从 2 重新开始，确认和回执仍以整本的原始块顺序为准。
typedef DocumentSheet = ({String name, int start, int length});
typedef _TableData = ({
  List<Map<String, String>> rows,
  List<DocumentSheet> sheets,
});

/// 表头是逻辑行 1。仅解读服务器生成的 JSON 行，不在手机重读文件或重建
/// 入库正文。单元格内的换行属于值，不参与定位，任一行异常都拒绝整份展示。
_TableData _tableRows(List<Json> blocks, {required bool workbook}) {
  final rows = <Map<String, String>>[];
  final sheets = <DocumentSheet>[];
  final names = <String>{};
  var start = 0;
  String? sheet;
  List<String>? headers;
  for (final block in blocks) {
    final content = block['content'] as String;
    final record = jsonDecode(content);
    Object? fields = record;
    if (workbook) {
      if (record is! Map<String, dynamic> ||
          !listEquals(record.keys.toList(), const ['sheet', 'values'])) {
        throw const FormatException('Invalid workbook record');
      }
      final name = record['sheet'];
      if (name is! String ||
          name.trim().isEmpty ||
          _invalidHeader.hasMatch(name)) {
        throw const FormatException('Invalid worksheet name');
      }
      // 只有新表的首条记录可重置表头。表号或表名任一项单独跳变、
      // 重用旧表名、回到前表，都会被名称去重或下方完整定位比对拒绝。
      if (sheet != name) {
        if (names.length == 16 || !names.add(name.toLowerCase())) {
          throw const FormatException('Invalid worksheet sequence');
        }
        if (sheet != null) {
          sheets.add((name: sheet, start: start, length: rows.length - start));
        }
        sheet = name;
        start = rows.length;
        headers = null;
      }
      fields = record['values'];
    }
    final prefix = workbook ? 'sheet:${names.length};' : '';
    if (block['locator'] != '${prefix}row:${rows.length - start + 2}') {
      throw const FormatException('Nonconsecutive table row');
    }
    // jsonDecode 遇到重复键会静默覆盖。按原插入顺序回编码比对紧凑格式，
    // 同时排除重复键、额外空白和非约定转义。仅用于校验，不替换原文。
    if (fields is! Map<String, dynamic> ||
        fields.length < 2 ||
        fields.length > 64 ||
        fields.keys.any((key) =>
            key.isEmpty || key != key.trim() || _invalidHeader.hasMatch(key)) ||
        fields.values
            .any((cell) => cell is! String || _invalidCell.hasMatch(cell)) ||
        fields.values.every((cell) => (cell as String).trim().isEmpty) ||
        jsonEncode(record) != content) {
      throw const FormatException('Invalid table record');
    }
    final keys = fields.keys.toList();
    headers ??= keys;
    if (!listEquals(headers, keys)) {
      throw const FormatException('Inconsistent table headers');
    }
    rows.add(Map<String, String>.unmodifiable(fields));
  }
  if (sheet != null) {
    sheets.add((name: sheet, start: start, length: rows.length - start));
  }
  return (rows: List.unmodifiable(rows), sheets: List.unmodifiable(sheets));
}

/// 完整只读预览。旧服务缺少入库凭据时仍展示段落，但不能提交。
/// 不从正文自行计算指纹：指纹与解析结果的绑定由服务器负责。
class DocumentImportPreview {
  final List<Json> blocks;
  final List<Map<String, String>>? tableRows;
  final List<DocumentSheet> sheets;
  DocumentPreviewKind get kind => sheets.isNotEmpty
      ? DocumentPreviewKind.workbook
      : tableRows != null
          ? DocumentPreviewKind.table
          : DocumentPreviewKind.document;
  final String? fileId, fingerprint;
  final int? sourceVersion;
  final String? parserVersion;
  final bool importable;
  // 模式来自发起请求时冻结的仓储，不由服务端返回值反向决定用户授权。
  final bool ocr;
  final String? limitMessage;

  DocumentImportPreview._(
      this.blocks,
      this.fileId,
      this.sourceVersion,
      this.parserVersion,
      this.fingerprint,
      this.importable,
      this.limitMessage,
      this.ocr,
      this.tableRows,
      this.sheets);

  factory DocumentImportPreview.parse(dynamic value, String requestedId,
      {bool ocr = false, int? longPages, bool external = false}) {
    if (value is! Map || value['blocks'] is! List) {
      throw const FormatException('Invalid document preview');
    }
    final workbook = value['parser_version'] == documentWorkbookParser;
    final table = workbook || value['parser_version'] == documentTableParser;
    final rawBlocks = value['blocks'] as List;
    if (table &&
        (ocr ||
            longPages != null ||
            value['file_id'] != requestedId ||
            rawBlocks.isEmpty ||
            rawBlocks.length > 2048)) {
      throw const FormatException('Invalid table preview');
    }
    // 只有已校验的外部长任务能使用外部解析器。同步入口不展示串入的外部正文。
    if (longPages == null &&
        (external || value['parser_version'] == externalLongOcrParser)) {
      throw const FormatException('Unexpected external OCR preview');
    }
    // 异步回执只允许六个必填字段，每段只含位置与文字。下方逐一校验
    // 字段类型和值，拒绝夹带额外的路由、凭据或替代正文。
    if (longPages != null && (value.length != 6 || rawBlocks.length > 2048)) {
      throw const FormatException('Invalid OCR preview');
    }
    final blocks = <Json>[];
    for (final block in rawBlocks) {
      if (block is! Map ||
          (longPages != null || table) && block.length != 2 ||
          block['locator'] is! String ||
          block['content'] is! String) {
        // 不过滤坏块后把部分正文作为完整预览让用户确认。
        throw const FormatException('Incomplete document preview');
      }
      blocks.add(Map.unmodifiable({
        'locator': block['locator'],
        'content': block['content'],
      }));
    }
    final file = value['file_id'];
    final source = value['source_version'];
    final parser = value['parser_version'];
    final fingerprint = value['preview_fingerprint'];
    // 两种模式必须双向隔离：OCR 不接受文字层结果，普通预览也不能把
    // OCR 当成无需识别风险提示的普通文字。未知版本仍只能只读查看。
    final longParser = external ? externalLongOcrParser : longOcrParser;
    final parserMatches = ocr
        ? parser == (longPages == null ? documentOcrParser : longParser)
        : const [
            'local-document-v1',
            'local-pdf-pypdf-7.4.2-v1',
            documentTableParser,
            documentWorkbookParser,
          ].contains(parser);
    // 与服务器相同，以单个换行连接所有原块，按 UTF-8 字节计量。
    // 表格与长件超限整份拒绝，其他同步预览保留原有只读行为。
    final contentBytes = blocks.fold<int>(
            0,
            (total, block) =>
                total + utf8.encode(block['content'] as String).length) +
        (blocks.isEmpty ? 0 : blocks.length - 1);
    if (table && contentBytes > 200 * 1024) {
      throw const FormatException('Table text exceeds limit');
    }
    final limitMessage = !parserMatches && (ocr || parser == documentOcrParser)
        ? '解析结果与所选模式不匹配，仅可查看，不能确认入库；请返回后重新打开对应预览。'
        : blocks.length > 2048
            ? '段落超过 2048 条，请拆分文件后重新上传；不会截断入库。'
            : contentBytes > 200 * 1024
                ? '完整正文超过 200 KiB（UTF-8，含段落换行），请拆分文件；不会截断入库。'
                : null;
    final importable = file == requestedId &&
        requestedId.length == 36 &&
        documentUuid.hasMatch(requestedId) &&
        source is int &&
        source == 1 &&
        parserMatches &&
        fingerprint is String &&
        fingerprint.length == 64 &&
        _digest.hasMatch(fingerprint) &&
        value['persisted'] == false &&
        limitMessage == null &&
        blocks.any((block) => (block['content'] as String).trim().isNotEmpty);
    if (longPages != null) {
      // 不从不完整、跳页或串页的响应中拼装异步预览，逐页核对所有段号。
      int page = 0, paragraph = 0;
      for (final row in blocks) {
        if (row['locator'] == 'page:${page + 1};paragraph:1') {
          page++;
          paragraph = 0;
        }
        paragraph++;
        final text = row['content'] as String;
        if (page == 0 ||
            row['locator'] != 'page:$page;paragraph:$paragraph' ||
            text.trim().isEmpty ||
            _invalidOcrText.hasMatch(text)) {
          throw const FormatException('Incomplete OCR page');
        }
      }
      if (!ocr || page != longPages || page < 1 || page > 32 || !importable) {
        throw const FormatException('Invalid OCR receipt');
      }
    }
    final data = table ? _tableRows(blocks, workbook: workbook) : null;
    return DocumentImportPreview._(
        List.unmodifiable(blocks),
        file is String ? file : null,
        source is int ? source : null,
        parser is String ? parser : null,
        fingerprint is String ? fingerprint : null,
        importable,
        limitMessage,
        ocr,
        data?.rows,
        data?.sheets ?? const []);
  }
}
