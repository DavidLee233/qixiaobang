import 'package:dio/dio.dart';
import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart' show kIsWeb;
// SDK 3.50 的迁移提示不影响标准 Material 兼容入口；保持官方 Flutter API。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../core/api.dart';
import '../../core/desktop.dart';
import '../../core/desktop_save.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';
import '../../core/web_download_button.dart';
import 'commerce_repository.dart';

import 'billing_model.dart';
import 'order_summary.dart';
import '../knowledge/document_import_preview.dart' show DocumentPreviewKind;
import '../knowledge/document_preview_page.dart';
import '../knowledge/long_ocr_page.dart';

class CommercePage extends StatefulWidget {
  final CommerceRepository repository;
  final String section;
  const CommercePage(
      {super.key, required this.repository, required this.section});
  @override
  State<CommercePage> createState() => _CommerceState();
}

class _CommerceState extends State<CommercePage> {
  static const expansionCost = 100;
  String key = CommerceRepository.newKey(), kind = '', source = '';
  DateTimeRange? range;
  String get path => switch (widget.section) {
        '订阅套餐' => '/commerce/products',
        '订阅记录' => '/commerce/subscriptions',
        '周期权益' => '/commerce/entitlement-plans',
        '账单' => '/commerce/orders',
        '帮豆明细' => '/commerce/ledger',
        '额度批次' => '/commerce/batches',
        '推荐有礼' => '/commerce/referrals',
        _ => '/commerce/summary'
      };
  late final BillingModel model = BillingModel(widget.repository, path);
  String? checking;

  Future<void> checkOrder(String id) async {
    if (checking != null || model.saving) return;
    final session = widget.repository.api.token;
    bool sameSession() => widget.repository.api.token == session;
    setState(() => checking = id);
    try {
      var review = await model.review(id);
      if (!mounted || !sameSession()) return;
      final restore = review.canRestore;
      if (restore) {
        if (!await showPaymentReview(context, review) ||
            !mounted ||
            !sameSession()) {
          return;
        }
        review = await model.review(id, restore: true);
        if (!mounted || !sameSession()) return;
      }
      // 核对期间可能有新退款，列表和汇总沿用当前筛选重新读取。
      final result = showPaymentReview(context, review, afterRestore: restore);
      await model.load();
      await result;
    } on ApiFailure catch (e) {
      if (mounted && sameSession()) {
        await inform(
            context,
            switch (e.code) {
              'SANDBOX_DISABLED' => '当前环境未开放沙盒订单核对。',
              'NOT_FOUND' => '找不到这笔订单，请刷新账单。',
              _ => '暂时无法确认订单状态，请稍后重新核对，无需再下单。'
            });
      }
    } finally {
      if (mounted) setState(() => checking = null);
    }
  }

  Future<void> apply() async {
    try {
      await model.apply(
          kind: kind,
          source: source,
          start: range?.start,
          end: range == null
              ? null
              : DateTime(
                  range!.end.year, range!.end.month, range!.end.day + 1));
    } catch (e) {
      if (mounted) inform(context, '$e');
    }
  }

  Future<void> command(BuildContext c, String path, Json body) async {
    if (model.saving) return;
    try {
      final result = await model.mutate('POST', path, body, key: key);
      key = CommerceRepository.newKey();
      await model.load();
      if (c.mounted) {
        showDialog<void>(
            context: c,
            builder: (c) => AlertDialog(
                    title: const Text('服务端回执'),
                    content: SingleChildScrollView(
                        child: path == '/commerce/orders' && result is Map
                            ? SelectableText(
                                '沙盒订单已创建，不会扣款。请在「账单」核对最新状态。\n订单号：${result['id']}')
                            : Details(result)),
                    actions: [
                      TextButton(
                          onPressed: () => Navigator.pop(c),
                          child: const Text('关闭'))
                    ]));
      }
    } catch (e) {
      if (c.mounted) inform(c, '$e');
    }
  }

  @override
  Widget build(BuildContext context) => DataPage(
      title: widget.section,
      model: model,
      content: (c, m) =>
          Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            if (path == '/commerce/referrals') ...[
              Details(m.data),
              FilledButton.icon(
                  onPressed: () async {
                    await Clipboard.setData(
                        ClipboardData(text: '${m.data['code']}'));
                    if (c.mounted) inform(c, '推荐码已复制');
                  },
                  icon: const Icon(Icons.copy),
                  label: const Text('复制我的推荐码')),
              OutlinedButton(
                  onPressed: m.data['bound'] != null && m.data['bound'] != false
                      ? null
                      : () async {
                          await Navigator.push(
                              c,
                              MaterialPageRoute<bool>(
                                  builder: (_) => FieldsPage(
                                      title: '绑定推荐码',
                                      fields: const {'code': '推荐码'},
                                      notice:
                                          '绑定后不可修改，不能绑定自己的推荐码；跨企业资格与奖励由服务端确认。',
                                      submit: (v) async {
                                        await m.mutate('POST',
                                            '/commerce/referrals/bind', v,
                                            key: key);
                                        key = CommerceRepository.newKey();
                                      })));
                          await m.load();
                        },
                  child: const Text('绑定推荐码')),
            ] else if (path == '/commerce/summary') ...[
              Card(
                  color: const Color(0xff24272d),
                  child: Padding(
                      padding: const EdgeInsets.all(24),
                      child: Text('${m.data['available_points']} 帮豆',
                          style: const TextStyle(
                              color: Color(0xffd7bb7b), fontSize: 30)))),
              Details({
                for (final field in const [
                  'reserved_points',
                  'consumed_points',
                  'capacity_bytes',
                  'used_bytes',
                  'reserved_bytes',
                ])
                  field: m.data[field],
              }),
              if (m.data['sandbox'] == true)
                const Padding(
                  padding: EdgeInsets.symmetric(vertical: 8),
                  child: Text('沙盒测试额度'),
                ),
              if (m.data['available_points'] is int &&
                  m.data['available_points'] < expansionCost)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 8),
                  child: Text(
                      '帮豆余额不足。兑换需要 $expansionCost 帮豆，还差 ${expansionCost - (m.data['available_points'] as int)} 帮豆。'),
                ),
              FilledButton(
                  onPressed: m.loading ||
                          m.saving ||
                          m.data['available_points'] is! int ||
                          m.data['available_points'] < expansionCost
                      ? null
                      : () async {
                          if (await confirm(c, '兑换永久容量',
                              '每份 $expansionCost 帮豆兑换 1 GiB，此次 1 份；以服务端价格和余额校验为准。')) {
                            if (c.mounted) {
                              await command(
                                  c, '/commerce/expansions', {'units': 1});
                            }
                          }
                        },
                  child: const Text('兑换1 GiB永久扩容')),
              TextButton(
                  onPressed: () => Navigator.push(
                      c,
                      MaterialPageRoute<void>(
                          builder: (_) => CommercePage(
                              repository: widget.repository, section: '周期权益'))),
                  child: const Text('查看周期权益')),
            ] else ...[
              if (path == '/commerce/orders' || path == '/commerce/ledger') ...[
                DropdownButtonFormField<String>(
                    key: ValueKey('kind-$kind'),
                    initialValue: kind,
                    decoration: const InputDecoration(labelText: '交易类型 / 状态'),
                    items: [
                      for (final e in (path == '/commerce/orders'
                              ? const {
                                  '': '全部',
                                  ...orderStates,
                                }
                              : const {
                                  '': '全部',
                                  'grant': '发放',
                                  'revoke': '权益收回',
                                  'reserve': '预留',
                                  'consume': '消耗',
                                  'release': '释放'
                                })
                          .entries)
                        DropdownMenuItem(value: e.key, child: Text(e.value))
                    ],
                    onChanged:
                        m.loading ? null : (v) => setState(() => kind = v!)),
                const SizedBox(height: 12),
                DropdownButtonFormField<String>(
                    key: ValueKey('source-$source'),
                    initialValue: source,
                    decoration: InputDecoration(
                        labelText: '来源',
                        helperText:
                            path == '/commerce/orders' ? '订单暂不支持来源筛选' : null),
                    items: [
                      for (final e in (path == '/commerce/orders'
                              ? const {
                                  '': '全部来源',
                                }
                              : const {
                                  '': '全部来源',
                                  'sandbox_grant': '沙盒发放',
                                  'sandbox_cycle': '沙盒周期权益',
                                  'sandbox_payment': '沙盒订单',
                                  'sandbox_referral': '沙盒推荐',
                                  'usage': '使用',
                                  'storage_expansion': '容量兑换'
                                })
                          .entries)
                        DropdownMenuItem(value: e.key, child: Text(e.value))
                    ],
                    onChanged: m.loading || path == '/commerce/orders'
                        ? null
                        : (v) => setState(() => source = v!)),
                TextButton.icon(
                    onPressed: m.loading
                        ? null
                        : () async {
                            final value = await showDateRangePicker(
                                context: c,
                                firstDate: DateTime(2020),
                                lastDate:
                                    DateTime.now().add(const Duration(days: 1)),
                                initialDateRange: range,
                                helpText: '选择交易日期（含结束日）');
                            if (value != null && mounted) {
                              setState(() => range = value);
                            }
                          },
                    icon: const Icon(Icons.date_range),
                    label: Text(range == null
                        ? '选择时间范围'
                        : '${range!.start.toString().substring(0, 10)} 至 ${range!.end.toString().substring(0, 10)}')),
                Row(children: [
                  FilledButton(
                      onPressed: m.loading ? null : apply,
                      child: const Text('应用筛选')),
                  TextButton(
                      onPressed: m.loading
                          ? null
                          : () {
                              setState(() {
                                kind = '';
                                source = '';
                                range = null;
                              });
                              apply();
                            },
                      child: const Text('清除筛选'))
                ]),
                if (path == '/commerce/orders')
                  Card(
                      child: Padding(
                          padding: const EdgeInsets.all(16),
                          child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                const Text('消费汇总 · 当前状态与下单时间（非本页合计）'),
                                if (model.summaryLoading)
                                  const LinearProgressIndicator(),
                                if (model.summary != null)
                                  Details(model.summary),
                                if (model.summaryError != null) ...[
                                  Text('汇总暂不可用：${model.summaryError}'),
                                  TextButton(
                                      onPressed: () => model.load(),
                                      child: const Text('重试汇总'))
                                ]
                              ]))),
              ],
              if (rows(m.data).isEmpty)
                Padding(
                    padding: const EdgeInsets.all(24),
                    child:
                        Text(path == '/commerce/products' ? '暂无可用套餐' : '暂无记录')),
              for (final row in rows(m.data))
                Card(
                    child: Padding(
                        padding: const EdgeInsets.all(16),
                        child: Column(children: [
                          if (path == '/commerce/orders' &&
                              row['snapshot'] is Map)
                            OrderSummary(
                                order: row,
                                checking: checking == row['id'],
                                onReview: checking != null ||
                                        m.loading ||
                                        m.saving ||
                                        row['id'] is! String
                                    ? null
                                    : () => checkOrder(row['id'] as String))
                          else if (path == '/commerce/products')
                            PlanSummary(plan: row)
                          else
                            Details(row),
                          if (path == '/commerce/products')
                            FilledButton(
                                onPressed: m.saving
                                    ? null
                                    : () async {
                                        if (await confirm(c, '创建待支付订单',
                                            '${row['name']} · ${planPrice(row)}。仅创建沙盒订单，不会扣款。权益以服务端核验结果为准。')) {
                                          if (c.mounted) {
                                            await command(c, '/commerce/orders',
                                                {'product_id': row['id']});
                                          }
                                        }
                                      },
                                child: const Text('创建沙盒订单'))
                        ]))),
            ]
          ]));
}

class FilesPage extends StatefulWidget {
  final CommerceRepository repository;
  const FilesPage({super.key, required this.repository});
  @override
  State<FilesPage> createState() => _FilesState();
}

class _FilesState extends State<FilesPage> {
  Uint8List? bytes;
  String? filename, id;
  int chunkBytes = 1048576;
  double progress = 0;
  bool uploading = false;
  String key = CommerceRepository.newKey();
  Object? uploadError;
  String purpose = 'document';

  static final _tableName = RegExp(r'\.(csv|tsv|xlsx)$', caseSensitive: false);

  /// 读取前按文件类型说明解析方式，OCR 仅由独立按钮授权。确认期间冻结
  /// 会话和端点，取消或切换身份后不能拿旧文件的授权向新服务发起请求。
  Future<void> previewFile(BuildContext context, Json row,
      {bool ocr = false}) async {
    final repository = widget.repository;
    final api = repository.api;
    final token = api.token, identity = api.recordingIdentity;
    final endpoint = api.dio.options.baseUrl;
    final fileId = '${row['id']}';
    final extension =
        _tableName.firstMatch('${row['name']}')?.group(1)?.toLowerCase();
    final kind = switch (extension) {
      'xlsx' => DocumentPreviewKind.workbook,
      'csv' || 'tsv' => DocumentPreviewKind.table,
      _ => DocumentPreviewKind.document,
    };
    final message = ocr
        ? '服务器将对 PDF 所有页图像进行本地识别，最多4页，超过限制整份拒绝。'
            '不会发送第三方，不自动入库；识别可能出错，需对照原文件逐页核对数字、人名和单位。'
            '支持中英印刷体，不保证手写和表格识别效果。是否继续？'
        : kind == DocumentPreviewKind.workbook
            ? '服务器将在本地读取整本 XLSX，按各表首行表头解析。'
                '源文件最多 1 MiB，正文最多 200 KiB。'
                '数值按底层存值读取，建议先将日期、百分比和带前导零的编号转为文本。'
                '不发送第三方，不自动 OCR 或入库。是否继续？'
            : kind == DocumentPreviewKind.table
                ? '服务器将在本地读取 CSV 或 TSV，按第一行表头解析全部记录。'
                    '源文件最多 1 MiB，解析正文最多 200 KiB。'
                    '不发送第三方，不自动 OCR 或入库。是否继续？'
                : '服务器将读取此文件在本地提取文字，不发送第三方，不自动入库。'
                    'PDF 页码来自实体页，不保留原排版或表格结构；'
                    '扫描页、无文字、加密、损坏或过大的 PDF 会被拒绝，'
                    '不会自动转云解析或 OCR。是否继续？';
    if (!await confirm(context, ocr ? '扫描件 OCR 本地识别' : '本地解析预览', message)) {
      return;
    }
    if (!mounted ||
        !context.mounted ||
        !identical(widget.repository, repository) ||
        api.token != token ||
        api.recordingIdentity != identity ||
        api.dio.options.baseUrl != endpoint) {
      return;
    }
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
          builder: (_) => DocumentPreviewPage(
              repository: repository,
              fileId: fileId,
              ocr: ocr,
              expectedKind: kind),
        ));
  }

  Future<void> upload(ResourceModel m) async {
    if (bytes == null || uploading) return;
    setState(() {
      uploading = true;
      uploadError = null;
    });
    try {
      if (id == null) {
        final created = await widget.repository.command(
            '/files/uploads',
            {
              'name': filename,
              'purpose': purpose,
              'size_bytes': bytes!.length,
            },
            key);
        id = '${created['id']}';
        chunkBytes = created['chunk_bytes'] as int;
      }
      await widget.repository.uploadChunks(id!, bytes!, chunkBytes, (value) {
        if (mounted) setState(() => progress = value);
      });
      bytes = null;
      filename = null;
      id = null;
      key = CommerceRepository.newKey();
      await m.load();
      if (mounted) inform(context, '服务端已确认上传完成');
    } catch (e) {
      if (mounted) setState(() => uploadError = e);
    } finally {
      if (mounted) setState(() => uploading = false);
    }
  }

  @override
  Widget build(BuildContext context) => DataPage(
        title: '文件与上传管理',
        model: ResourceModel(widget.repository, '/files'),
        content: (c, m) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            const Text('文件占用按真实字节计量。失败可续传；删除须后台清理完成后释放容量。单次最多 10 MiB（与服务端一致）。'),
            DropdownButton<String>(
              value: purpose,
              items: const [
                DropdownMenuItem(value: 'document', child: Text('文档')),
                DropdownMenuItem(value: 'audio', child: Text('会议音频')),
                DropdownMenuItem(value: 'avatar', child: Text('头像')),
              ],
              onChanged: uploading || id != null
                  ? null
                  : (v) => setState(() => purpose = v!),
            ),
            OutlinedButton.icon(
              onPressed: uploading || id != null
                  ? null
                  : () async {
                      final result = await FilePicker.platform.pickFiles(
                        withData: true,
                      );
                      if (result == null) return;
                      final file = result.files.single;
                      if (file.bytes == null ||
                          file.size == 0 ||
                          file.size > 10 * 1024 * 1024) {
                        if (c.mounted) inform(c, '请选择 1 字节至 10 MiB 的文件');
                        return;
                      }
                      setState(() {
                        bytes = file.bytes;
                        filename = file.name;
                        progress = 0;
                        key = CommerceRepository.newKey();
                      });
                    },
              icon: const Icon(Icons.upload_file),
              label: Text(filename ?? '选择文件'),
            ),
            if (bytes != null) ...[
              LinearProgressIndicator(value: progress),
              Text(
                  '${(progress * 100).toStringAsFixed(0)}% · ${bytes!.length} 字节'),
              FilledButton(
                onPressed: uploading ? null : () => upload(m),
                child: Text(
                  uploading
                      ? '上传中…'
                      : id == null
                          ? '开始上传'
                          : '查询分片并重试',
                ),
              ),
              TextButton(
                onPressed: uploading
                    ? null
                    : () async {
                        try {
                          if (id != null) {
                            await widget.repository.write(
                              'DELETE',
                              '/files/$id',
                              {},
                              key: 'cancel-$id',
                            );
                          }
                          setState(() {
                            bytes = null;
                            id = null;
                            filename = null;
                            key = CommerceRepository.newKey();
                          });
                          await m.load();
                        } catch (e) {
                          if (c.mounted) inform(c, '$e');
                        }
                      },
                child: const Text('取消并申请清理'),
              ),
            ],
            if (uploadError != null) Text('$uploadError'),
            if (rows(m.data).isEmpty)
              const Padding(padding: EdgeInsets.all(32), child: Text('还没有文件')),
            for (final row in rows(m.data))
              Card(
                child: Column(
                  children: [
                    ListTile(
                      title: Text('${row['name']}'),
                      subtitle:
                          Text('${row['size_bytes']} 字节 · ${row['state']}'),
                    ),
                    Wrap(
                      children: [
                        if (kIsWeb)
                          if (widget.repository.readyDownload(row)
                              case final file?)
                            WebDownloadButton(file,
                                key: ValueKey(
                                    (m.data, file.path, file.size, file.name)),
                                authorized: () =>
                                    !m.loading &&
                                    m.error == null &&
                                    rows(m.data).any((item) =>
                                        item['id'] == row['id'] &&
                                        item['state'] == 'ready' &&
                                        item['size_bytes'] == file.size &&
                                        item['name'] == file.name))
                          else
                            const TextButton(
                                onPressed: null, child: Text('授权下载'))
                        else
                          TextButton(
                            onPressed: row['state'] != 'ready'
                                ? null
                                : () async {
                                    try {
                                      final api = widget.repository.api;
                                      final token = api.token;
                                      final endpoint = api.dio.options.baseUrl;
                                      bool active() =>
                                          c.mounted &&
                                          token != null &&
                                          token == api.token &&
                                          endpoint == api.dio.options.baseUrl;
                                      final response = await widget
                                          .repository.api.dio
                                          .get<List<int>>(
                                        '/files/${row['id']}/download',
                                        options: Options(
                                          responseType: ResponseType.bytes,
                                          headers: {
                                            'Authorization':
                                                'Bearer ${widget.repository.api.token}',
                                          },
                                        ),
                                      );
                                      final content = Uint8List.fromList(
                                        response.data!,
                                      );
                                      if (nativeDesktop) {
                                        await saveDesktopCopy(
                                            '${row['name']}', content,
                                            active: active);
                                        return;
                                      }
                                      await FilePicker.platform.saveFile(
                                        fileName: '${row['name']}',
                                        bytes: content,
                                      );
                                    } catch (_) {
                                      if (c.mounted) {
                                        inform(c, '下载未完成，请检查网络和保存位置。');
                                      }
                                    }
                                  },
                            child: const Text('授权下载'),
                          ),
                        if (RegExp(r'\.(txt|md|docx|pdf)$',
                                    caseSensitive: false)
                                .hasMatch('${row['name']}') ||
                            _tableName.hasMatch('${row['name']}') &&
                                (row['purpose'] == null ||
                                    row['purpose'] == 'document'))
                          TextButton(
                            onPressed: row['state'] != 'ready'
                                ? null
                                : () => previewFile(c, row),
                            child: Text(_tableName.hasMatch('${row['name']}')
                                ? '预览表格'
                                : '预览文字'),
                          ),
                        if (row['state'] == 'ready' &&
                            RegExp(r'\.pdf$', caseSensitive: false)
                                .hasMatch('${row['name']}'))
                          TextButton(
                            onPressed: () => previewFile(c, row, ocr: true),
                            child: const Text('扫描件 OCR'),
                          ),
                        if (row['state'] == 'ready' &&
                            (row['purpose'] == null ||
                                row['purpose'] == 'document') &&
                            RegExp(r'\.pdf$', caseSensitive: false)
                                .hasMatch('${row['name']}'))
                          TextButton(
                            onPressed: () => Navigator.push(
                                c,
                                MaterialPageRoute<void>(
                                    builder: (_) => LongOcrPage(
                                        repository: widget.repository,
                                        fileId: '${row['id']}'))),
                            child: const Text('长扫描件 OCR'),
                          ),
                        TextButton(
                          onPressed: () async {
                            if (!await confirm(
                                c, '删除文件', '文件立即不可下载；后台清理完成后回收容量。')) {
                              return;
                            }
                            try {
                              await widget.repository.write(
                                'DELETE',
                                '/files/${row['id']}',
                                {},
                                key: 'delete-${row['id']}',
                              );
                              await m.load();
                            } catch (e) {
                              if (c.mounted) inform(c, '$e');
                            }
                          },
                          child: const Text('删除'),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
          ],
        ),
      );
}
