import 'dart:convert';

import '../../core/api.dart';
import '../../core/resource.dart';

enum CapabilityKind {
  skill('skills', '技能'),
  mcp('mcp-services', 'MCP 服务');

  final String collection, label;
  const CapabilityKind(this.collection, this.label);
}

enum CapabilityScope {
  platform('/admin/capabilities', '平台运营'),
  company('/company/capabilities', '企业管理'),
  member('/capabilities', '受权目录');

  final String prefix, label;
  const CapabilityScope(this.prefix, this.label);
}

Json _map(dynamic value) {
  if (value is! Map) throw const FormatException('接口对象不完整');
  return Json.from(value);
}

String _text(Json value, String key) {
  if (value[key] is! String) throw const FormatException('接口文字不完整');
  return value[key] as String;
}

int _integer(Json value, String key, {int minimum = 0}) {
  final result = value[key];
  if (result is! int || result < minimum) {
    throw const FormatException('接口版本或分页不完整');
  }
  return result;
}

int? _revision(Json value, String key) =>
    value[key] == null ? null : _integer(value, key, minimum: 1);

bool _boolean(Json value, String key) {
  if (value[key] is! bool) throw const FormatException('接口权限不完整');
  return value[key] as bool;
}

/// 入口不从企业 role 推测运营身份；接口缺失、格式变化均不能授予写权限。
class CapabilityAccess {
  final bool platform, company;
  const CapabilityAccess({required this.platform, required this.company});
  factory CapabilityAccess.fromWire(dynamic data) {
    final value = _map(data);
    if (value['mcp_execution_enabled'] != false) {
      throw const FormatException('当前页面只支持 MCP 登记');
    }
    return CapabilityAccess(
      platform: _boolean(value, 'is_platform_admin'),
      company: _boolean(value, 'is_company_admin'),
    );
  }

  bool permits(CapabilityScope scope) => switch (scope) {
        CapabilityScope.platform => platform,
        CapabilityScope.company => company,
        CapabilityScope.member => true,
      };
}

/// 只保留页面需要的公开白名单，额外凭据字段不进入界面状态。
/// catalogVersion 与 settingVersion 属于不同聚合，禁止相互替代。
class CapabilityItem {
  final String id, slug, title, description, status;
  final CapabilityKind kind;
  final int catalogVersion, latestRevision;
  final int? activeRevision, selectedRevision, settingVersion;
  final bool? enabled, available;
  const CapabilityItem({
    required this.id,
    required this.kind,
    required this.slug,
    required this.title,
    required this.description,
    required this.status,
    required this.catalogVersion,
    required this.latestRevision,
    required this.activeRevision,
    this.selectedRevision,
    this.settingVersion,
    this.enabled,
    this.available,
  });

  factory CapabilityItem.fromWire(
      dynamic data, CapabilityKind kind, CapabilityScope scope) {
    final value = _map(data);
    if (value['kind'] != (kind == CapabilityKind.skill ? 'skill' : 'mcp') ||
        !{'draft', 'published', 'approved', 'disabled'}
            .contains(value['status'])) {
      throw const FormatException('目录状态不符合契约');
    }
    if (kind == CapabilityKind.mcp &&
        scope != CapabilityScope.platform &&
        value['execution_enabled'] != false) {
      throw const FormatException('当前页面只支持 MCP 登记');
    }
    return CapabilityItem(
      id: _text(value, 'id'),
      kind: kind,
      slug: _text(value, 'slug'),
      title: _text(value, 'title'),
      description: _text(value, 'description'),
      status: _text(value, 'status'),
      catalogVersion: _integer(value, 'version', minimum: 1),
      latestRevision: _integer(value, 'latest_revision', minimum: 1),
      activeRevision: _revision(value, 'active_revision'),
      selectedRevision: scope == CapabilityScope.platform
          ? null
          : _revision(value, 'selected_revision'),
      settingVersion: scope == CapabilityScope.platform
          ? null
          : _integer(value, 'setting_version'),
      enabled:
          scope == CapabilityScope.platform ? null : _boolean(value, 'enabled'),
      available: scope == CapabilityScope.platform
          ? null
          : _boolean(value, 'available'),
    );
  }
}

class CapabilityRevision {
  final int revision, catalogVersion;
  final String state;
  final String? prompt, connector, reviewReason, publishedAt;
  final List<Json> tools;
  const CapabilityRevision({
    required this.revision,
    required this.catalogVersion,
    required this.state,
    this.prompt,
    this.connector,
    this.reviewReason,
    this.publishedAt,
    this.tools = const [],
  });

  factory CapabilityRevision.fromWire(dynamic data, CapabilityKind kind) {
    final value = _map(data);
    final state = _text(value, 'state');
    if (!{'draft', 'pending', 'published', 'approved', 'rejected'}
        .contains(state)) {
      throw const FormatException('版本状态不符合契约');
    }
    final content = kind == CapabilityKind.skill
        ? {'plain_prompt': _text(value, 'plain_prompt')}
        : {
            'connector_key': _text(value, 'connector_key'),
            'tools': value['tools'],
          };
    validateCapabilityContent(kind, content);
    return CapabilityRevision(
      revision: _integer(value, 'revision', minimum: 1),
      catalogVersion: _integer(value, 'catalog_version', minimum: 1),
      state: state,
      prompt: content['plain_prompt'] as String?,
      connector: content['connector_key'] as String?,
      tools: kind == CapabilityKind.mcp
          ? (content['tools'] as List).map((e) => Json.from(e as Map)).toList()
          : const [],
      reviewReason: value['review_reason'] as String?,
      publishedAt: value['published_at'] as String?,
    );
  }
}

class CapabilitySlice<T> {
  final List<T> items;
  final int total, page, pageSize;
  const CapabilitySlice(this.items, this.total, this.page, this.pageSize);
  factory CapabilitySlice.fromWire(dynamic data, T Function(dynamic) parse) {
    final value = _map(data);
    if (value['items'] is! List) throw const FormatException('目录列表不完整');
    final page = _integer(value, 'page', minimum: 1);
    final size = _integer(value, 'page_size', minimum: 1);
    final total = _integer(value, 'total');
    final items = (value['items'] as List).map(parse).toList();
    if (size > 100 || items.length > size || total < items.length) {
      throw const FormatException('目录分页不符合契约');
    }
    return CapabilitySlice(items, total, page, size);
  }

  bool get hasNext => page * pageSize < total;
}

void _require(bool allowed, String message) {
  if (!allowed) throw FormatException(message);
}

/// 文本原样保存；JSON 只作数据校验，不解析引用、不运行模板、不发现工具。
/// 这里提供填写反馈；权限、最终 schema、事务和状态转换仍由后端判定。
void validateCapabilityContent(CapabilityKind kind, Json content) {
  bool text(dynamic value, int limit) =>
      value is String &&
      value.trim().isNotEmpty &&
      value.runes.length <= limit &&
      !value.contains('\u0000');
  if (kind == CapabilityKind.skill) {
    _require(content.length == 1 && text(content['plain_prompt'], 24000),
        '请填写非空纯文本提示词，最多 24000 字，不含空字符');
    return;
  }
  _require(
      content.length == 2 &&
          text(content['connector_key'], 100) &&
          RegExp(r'^[a-z][a-z0-9_.-]{0,99}$')
              .hasMatch(content['connector_key'] as String),
      '连接器标识应为小写字母开头的受控符号名，不能填写地址或命令');
  final tools = content['tools'];
  _require(tools is List && tools.isNotEmpty && tools.length <= 20,
      '请填写 1 至 20 个只读工具');
  final names = <String>{};
  for (final raw in tools as List) {
    _require(raw is Map, '每个工具都需要填写 JSON 对象');
    final tool = _map(raw);
    const fields = {
      'name',
      'description',
      'read_only',
      'input_schema',
      'output_schema'
    };
    _require(tool.length == fields.length && fields.containsAll(tool.keys),
        '工具只允许名称、说明、只读声明、输入架构和输出架构，不接受凭据、地址或命令');
    _require(
        text(tool['name'], 100) &&
            RegExp(r'^[a-zA-Z][a-zA-Z0-9_.-]{0,99}$')
                .hasMatch(tool['name'] as String) &&
            names.add(tool['name'] as String),
        '工具名称无效或重复');
    _require(text(tool['description'], 2000), '请填写工具说明，最多 2000 字');
    _require(tool['read_only'] == true, '只允许登记明确声明 read_only 为 true 的工具');
    for (final key in ['input_schema', 'output_schema']) {
      final schema = tool[key];
      _require(schema is Map && schema['type'] == 'object',
          '工具输入与输出架构必须是 type 为 object 的 JSON 对象');
      final pending = <dynamic>[schema];
      var count = 0;
      while (pending.isNotEmpty) {
        final current = pending.removeLast();
        _require(++count <= 2000, '工具架构过于复杂，请精简后提交');
        if (current is Map) {
          _require(
              !current.keys
                  .any((k) => {r'$ref', r'$dynamicRef', r'$id'}.contains(k)),
              '架构不允许引用或外部标识，请直接填写结构');
          pending.addAll(current.values);
        } else if (current is List) {
          pending.addAll(current);
        }
      }
    }
  }
  _require(utf8.encode(jsonEncode(content)).length <= 64000,
      'MCP 登记内容过大，请将 JSON 缩减至 64000 字节以内');
}

String capabilityError(Object error) {
  final status = error is ApiFailure ? error.status : null;
  final code = error is ApiFailure ? error.code : null;
  final message = switch ((status, code)) {
    (401, _) => '登录已失效，请重新登录。',
    (403, _) => '当前身份没有此操作权限，请重新检查权限。',
    (404, _) => '目录或版本不存在，或服务尚未部署，请刷新核对。',
    (409, _) => '目录或企业设置已变化，或此版本不能执行该操作。请刷新后重新确认；未自动重投。',
    (422, 'capability_read_only_required') => '只允许登记只读工具，请核对清单。',
    (422, _) => '填写内容未通过服务端校验，请核对字段、版本和架构。',
    _ => '操作未确认完成，请刷新核对服务端状态后再决定是否提交。',
  };
  final id = error is ApiFailure ? error.requestId : null;
  return '$message${id != null && RegExp(r'^[A-Za-z0-9._:-]{1,100}$').hasMatch(id) ? '\n请求编号：$id' : ''}';
}

/// 复用现有认证与 data 信封，不传企业/成员 ID，不读 Vault，不输出正文日志。
/// 所有路径与字段来自 capability-admin 接口文档；无任意 URL/命令/执行端口。
/// 写请求只发送一次，不乐观更新、不自动重试；成功后由 Model 重新查询。
class CapabilityAdminRepository {
  final Repository repository;
  CapabilityAdminRepository(this.repository);

  Future<CapabilityAccess> access() async =>
      CapabilityAccess.fromWire(await repository.get('/capabilities/access'));

  String path(CapabilityKind kind, CapabilityScope scope, [String? id]) =>
      '${scope.prefix}/${kind.collection}${id == null ? '' : '/${Uri.encodeComponent(id)}'}';

  Future<CapabilitySlice<CapabilityItem>> catalog(
          CapabilityKind kind, CapabilityScope scope, int page) async =>
      CapabilitySlice.fromWire(
        await repository
            .get(path(kind, scope), {'page': page, 'page_size': 20}),
        (data) => CapabilityItem.fromWire(data, kind, scope),
      );

  Future<CapabilityItem> details(CapabilityItem item) async =>
      CapabilityItem.fromWire(
        await repository
            .get(path(item.kind, CapabilityScope.platform, item.id)),
        item.kind,
        CapabilityScope.platform,
      );

  Future<CapabilitySlice<CapabilityRevision>> versions(
          CapabilityItem item, int page) async =>
      CapabilitySlice.fromWire(
        await repository.get(
            '${path(item.kind, CapabilityScope.platform, item.id)}/versions',
            {'page': page, 'page_size': 20}),
        (data) => CapabilityRevision.fromWire(data, item.kind),
      );

  Future<void> create(CapabilityKind kind, Json metadata, Json content) async {
    validateCapabilityContent(kind, content);
    await repository.write('POST', path(kind, CapabilityScope.platform), {
      'slug': metadata['slug'],
      'title': metadata['title'],
      'description': metadata['description'],
      ...content,
    });
  }

  Future<void> draft(CapabilityItem item, Json content,
      {CapabilityRevision? revision}) async {
    validateCapabilityContent(item.kind, content);
    await repository.write(
        revision == null ? 'POST' : 'PATCH',
        '${path(item.kind, CapabilityScope.platform, item.id)}/versions${revision == null ? '' : '/${revision.revision}'}',
        {
          'version': revision?.catalogVersion ?? item.catalogVersion,
          ...content
        });
  }

  Future<void> transition(
      CapabilityItem item, CapabilityRevision revision, String action,
      {String? reason, String? decision}) async {
    _require(
        (item.kind == CapabilityKind.skill && action == 'publish') ||
            (item.kind == CapabilityKind.mcp &&
                {'submit', 'review'}.contains(action)),
        '不支持此操作');
    await repository.write(
        'POST',
        '${path(item.kind, CapabilityScope.platform, item.id)}/versions/${revision.revision}/$action',
        {
          'version': revision.catalogVersion,
          if (reason != null) 'reason': reason,
          if (decision != null) 'decision': decision
        });
  }

  Future<void> disable(CapabilityItem item, String reason) async {
    await repository.write(
        'POST',
        '${path(item.kind, CapabilityScope.platform, item.id)}/disable',
        {'version': item.catalogVersion, 'reason': reason});
  }

  Future<void> configure(
      CapabilityItem item, bool enabled, int? revision) async {
    _require(
        item.settingVersion != null &&
            (!enabled || (revision != null && revision > 0)),
        '启用必须明确选择可用版本并携带企业设置版本');
    await repository
        .write('PUT', path(item.kind, CapabilityScope.company, item.id), {
      'version': item.settingVersion,
      'enabled': enabled,
      'revision': enabled ? revision : null
    });
  }
}
