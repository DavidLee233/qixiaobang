import 'dart:convert';

// 当前项目沿用标准 Flutter Material 入口。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/resource.dart';
import 'capability_admin_editor.dart';
import 'capability_session_boundary.dart';
import 'capability_admin_model.dart';
import 'capability_admin_repository.dart';

/// 所有成员均有只读目录入口。可管理范围由进入页面后的 access 接口决定。
/// 会话更换时隐藏旧入口；正式集成只需传现有 Session，不修改全局组合根。
class CapabilityAdminEntry extends StatelessWidget {
  final Session session;
  const CapabilityAdminEntry({super.key, required this.session});
  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: session,
        builder: (c, _) => session.identity == null
            ? const SizedBox.shrink()
            : ListTile(
                title: const Text('技能与 MCP'),
                subtitle: const Text('受权目录、企业启停与平台发布'),
                trailing: const Icon(Icons.chevron_right),
                onTap: () => Navigator.push(
                    c,
                    MaterialPageRoute<void>(
                        builder: (_) => CapabilityAdminPage(
                            repository: Repository(session.api),
                            session: session))),
              ),
      );
}

class CapabilityAdminPage extends StatelessWidget {
  final Repository repository;
  final Session? session;
  const CapabilityAdminPage(
      {super.key, required this.repository, this.session});
  @override
  Widget build(BuildContext context) => CapabilitySessionBoundary(
      session: session,
      child: _CatalogPage(
          repository: CapabilityAdminRepository(repository), session: session));
}

class _CatalogPage extends StatefulWidget {
  final CapabilityAdminRepository repository;
  final Session? session;
  const _CatalogPage({required this.repository, this.session});
  @override
  State<_CatalogPage> createState() => _CatalogPageState();
}

class _CatalogPageState extends State<_CatalogPage> {
  late final CapabilityAdminModel model;
  @override
  void initState() {
    super.initState();
    model = CapabilityAdminModel(widget.repository)..load();
  }

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  Future<void> editor() async {
    await Navigator.push(
        context,
        MaterialPageRoute<bool>(
            builder: (_) => CapabilitySessionBoundary(
                session: widget.session,
                child: CapabilityDraftEditor(
                  kind: model.kind,
                  creating: true,
                  submit: (metadata, content) => model.mutate(() =>
                      widget.repository.create(model.kind, metadata, content)),
                  errorMessage: () => model.error,
                ))));
  }

  Future<void> versions(CapabilityItem item) async {
    await Navigator.push(
        context,
        MaterialPageRoute<void>(
            builder: (_) => CapabilitySessionBoundary(
                session: widget.session,
                child: _VersionsPage(
                    repository: widget.repository,
                    item: item,
                    session: widget.session))));
    if (mounted) await model.load(page: model.catalog?.page ?? 1);
  }

  Future<void> companySetting(CapabilityItem item) async {
    final selection = await showDialog<_CompanySelection>(
        context: context,
        builder: (_) => CapabilitySessionBoundary(
            session: widget.session, child: _CompanyDialog(item: item)));
    if (selection == null || !mounted) return;
    await model.mutate(() => widget.repository
        .configure(item, selection.enabled, selection.revision));
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: model,
        builder: (c, _) => Scaffold(
          appBar: AppBar(title: const Text('技能与 MCP'), actions: [
            IconButton(
                tooltip: '刷新目录与权限',
                onPressed:
                    model.busy || model.loading ? null : () => model.load(),
                icon: const Icon(Icons.refresh)),
          ]),
          body: ListView(padding: const EdgeInsets.all(20), children: [
            const Text('技能是有版本的纯文本；MCP 当前仅登记和审核只读工具，不连接或执行。'),
            const SizedBox(height: 12),
            if (model.access != null)
              Wrap(spacing: 8, runSpacing: 8, children: [
                for (final scope in CapabilityScope.values)
                  if (model.access!.permits(scope))
                    ChoiceChip(
                        label: Text(scope.label),
                        selected: model.scope == scope,
                        onSelected: model.loading || model.busy
                            ? null
                            : (_) => model.load(scope: scope)),
              ]),
            const SizedBox(height: 12),
            Wrap(spacing: 8, children: [
              for (final kind in CapabilityKind.values)
                ChoiceChip(
                    label: Text(kind.label),
                    selected: model.kind == kind,
                    onSelected: model.loading || model.busy
                        ? null
                        : (_) => model.load(kind: kind)),
            ]),
            const SizedBox(height: 12),
            if (model.scope == CapabilityScope.platform &&
                model.access?.platform == true)
              FilledButton.icon(
                  onPressed: model.canWrite ? editor : null,
                  icon: const Icon(Icons.add),
                  label: Text('新建${model.kind.label}草稿')),
            if (model.scope == CapabilityScope.company)
              const Text('企业默认关闭。启用时明确固定版本；平台发布不会自动升级企业选择。'),
            if (model.scope == CapabilityScope.member)
              const Text('这里只展示本企业已授权且平台可用的目录。需要调整授权时请联系企业管理员。'),
            if (model.loading || model.busy) const LinearProgressIndicator(),
            if (model.error != null)
              _ErrorNotice(model.error!, () => model.load(),
                  enabled: !model.busy && !model.loading),
            if (!model.loading && model.catalog?.items.isEmpty == true)
              const Padding(
                  padding: EdgeInsets.symmetric(vertical: 32),
                  child: Text('暂无目录记录')),
            for (final item in model.catalog?.items ?? <CapabilityItem>[])
              Card(
                  child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          Text(item.title,
                              style: Theme.of(c).textTheme.titleMedium),
                          const SizedBox(height: 8),
                          Text(item.description),
                          Text('标识：${item.slug}'),
                          Text('平台状态：${_stateLabel(item.status)}'),
                          Text('平台推荐版本：${_version(item.activeRevision)}'),
                          if (model.scope != CapabilityScope.platform) ...[
                            Text('企业固定版本：${_version(item.selectedRevision)}'),
                            Text(
                                '企业授权：${item.enabled == true ? '已启用' : '未启用'} · 当前${item.available == true ? '可用' : '不可用'}'),
                          ],
                          if (item.kind == CapabilityKind.mcp)
                            const Text('仅登记授权，执行能力未开放'),
                          if (model.scope == CapabilityScope.platform)
                            TextButton(
                                onPressed: model.canWrite
                                    ? () => versions(item)
                                    : null,
                                child: const Text('版本与发布管理')),
                          if (model.scope == CapabilityScope.company)
                            TextButton(
                                onPressed: model.canWrite
                                    ? () => companySetting(item)
                                    : null,
                                child: const Text('设置企业启停与版本')),
                        ],
                      ))),
            if (model.catalog != null)
              _Pagination(
                  page: model.catalog!.page,
                  total: model.catalog!.total,
                  hasNext: model.catalog!.hasNext,
                  enabled: !model.loading && !model.busy,
                  move: (page) => model.load(page: page)),
          ]),
        ),
      );
}

class _VersionsPage extends StatefulWidget {
  final CapabilityAdminRepository repository;
  final CapabilityItem item;
  final Session? session;
  const _VersionsPage(
      {required this.repository, required this.item, this.session});
  @override
  State<_VersionsPage> createState() => _VersionsPageState();
}

class _VersionsPageState extends State<_VersionsPage> {
  late final CapabilityVersionsModel model;
  @override
  void initState() {
    super.initState();
    model = CapabilityVersionsModel(widget.repository, widget.item)..load();
  }

  @override
  void dispose() {
    model.dispose();
    super.dispose();
  }

  Future<void> editor([CapabilityRevision? revision]) async {
    final snapshot = model.item;
    await Navigator.push(
        context,
        MaterialPageRoute<bool>(
            builder: (_) => CapabilitySessionBoundary(
                session: widget.session,
                child: CapabilityDraftEditor(
                  kind: snapshot.kind,
                  creating: false,
                  revision: revision,
                  submit: (_, content) => model.mutate(() => widget.repository
                      .draft(snapshot, content, revision: revision)),
                  errorMessage: () => model.error,
                ))));
  }

  Future<void> action(CapabilityRevision revision, String action,
      {String? decision}) async {
    final item = model.item;
    String? reason;
    if (action == 'review') {
      reason = await capabilityReason(
          context, decision == 'approve' ? '批准只读工具登记' : '驳回工具登记',
          reviewing: true, session: widget.session);
      if (reason == null) return;
    } else {
      final accepted = await capabilityConfirm(
          context,
          action == 'publish'
              ? '发布技能 v${revision.revision}'
              : '提交 MCP v${revision.revision} 审核',
          action == 'publish'
              ? '将把此版本设为平台推荐。企业已固定的版本保持原选择，需要企业管理员明确切换。'
              : '提交后本版本正文不可编辑；需要修改时新建草稿。此操作不连接服务或执行工具。',
          action == 'publish' ? '确认发布' : '确认提交',
          session: widget.session);
      if (!accepted) return;
    }
    if (!mounted) return;
    await model.mutate(() => widget.repository.transition(
        item, revision, action,
        decision: decision, reason: reason));
  }

  Future<void> disable() async {
    final item = model.item;
    final reason = await capabilityReason(context, '停用“${item.title}”',
        session: widget.session);
    if (reason == null || !mounted) return;
    await model.mutate(() => widget.repository.disable(item, reason));
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: model,
        builder: (c, _) => Scaffold(
          appBar: AppBar(title: const Text('版本与发布管理'), actions: [
            IconButton(
                tooltip: '刷新版本与权限',
                onPressed:
                    model.loading || model.busy ? null : () => model.load(),
                icon: const Icon(Icons.refresh)),
          ]),
          body: ListView(padding: const EdgeInsets.all(20), children: [
            Text(model.item.title, style: Theme.of(c).textTheme.titleLarge),
            Text(
                '平台状态：${_stateLabel(model.item.status)} · 推荐版本：${_version(model.item.activeRevision)}'),
            const SizedBox(height: 12),
            Wrap(spacing: 8, children: [
              FilledButton(
                  onPressed: model.canWrite ? () => editor() : null,
                  child: const Text('新增草稿版本')),
              OutlinedButton(
                  onPressed: model.canWrite && model.item.status != 'disabled'
                      ? disable
                      : null,
                  child: const Text('停用目录')),
            ]),
            if (model.item.kind == CapabilityKind.mcp)
              const Padding(
                  padding: EdgeInsets.symmetric(vertical: 12),
                  child: Text('审核只读工具登记清单，不验证外部服务真实行为，也不开放执行能力。')),
            if (model.loading || model.busy) const LinearProgressIndicator(),
            if (model.error != null)
              _ErrorNotice(model.error!, () => model.load(),
                  enabled: !model.busy && !model.loading),
            if (model.versions?.items.isEmpty == true) const Text('暂无版本'),
            for (final revision
                in model.versions?.items ?? <CapabilityRevision>[])
              Card(
                  child: Padding(
                      padding: const EdgeInsets.all(16),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          Text(
                              'v${revision.revision} · ${_stateLabel(revision.state)}',
                              style: Theme.of(c).textTheme.titleMedium),
                          if (revision.publishedAt != null)
                            Text('发布/批准时间（UTC）：${revision.publishedAt}'),
                          if (revision.reviewReason?.isNotEmpty == true)
                            Text('审核依据：${revision.reviewReason}'),
                          if (revision.prompt != null)
                            ExpansionTile(
                                title: const Text('查看纯文本提示词'),
                                children: [
                                  Padding(
                                      padding: const EdgeInsets.all(12),
                                      child: SelectableText(revision.prompt!))
                                ]),
                          if (revision.connector != null) ...[
                            Text('连接器标识：${revision.connector}'),
                            for (final tool in revision.tools)
                              ExpansionTile(
                                title: Text('${tool['name']} · 只读声明'),
                                subtitle: Text(tool['description'] as String),
                                children: [
                                  Padding(
                                      padding: const EdgeInsets.all(12),
                                      child: Column(
                                        crossAxisAlignment:
                                            CrossAxisAlignment.stretch,
                                        children: [
                                          const Text('输入架构'),
                                          SelectableText(
                                              const JsonEncoder.withIndent('  ')
                                                  .convert(
                                                      tool['input_schema'])),
                                          const SizedBox(height: 8),
                                          const Text('输出架构'),
                                          SelectableText(
                                              const JsonEncoder.withIndent('  ')
                                                  .convert(
                                                      tool['output_schema'])),
                                        ],
                                      ))
                                ],
                              ),
                          ],
                          Wrap(spacing: 8, runSpacing: 8, children: [
                            if (revision.state == 'draft')
                              TextButton(
                                  onPressed: model.canWrite
                                      ? () => editor(revision)
                                      : null,
                                  child: const Text('编辑草稿')),
                            if (model.item.kind == CapabilityKind.skill &&
                                {'draft', 'published'}.contains(revision.state))
                              FilledButton(
                                  onPressed: model.canWrite
                                      ? () => action(revision, 'publish')
                                      : null,
                                  child: Text(revision.state == 'draft'
                                      ? '发布此版本'
                                      : '设为平台推荐')),
                            if (model.item.kind == CapabilityKind.mcp &&
                                revision.state == 'draft')
                              FilledButton(
                                  onPressed: model.canWrite
                                      ? () => action(revision, 'submit')
                                      : null,
                                  child: const Text('提交审核')),
                            if (model.item.kind == CapabilityKind.mcp &&
                                revision.state == 'pending') ...[
                              FilledButton(
                                  onPressed: model.canWrite
                                      ? () => action(revision, 'review',
                                          decision: 'approve')
                                      : null,
                                  child: const Text('审核批准')),
                              OutlinedButton(
                                  onPressed: model.canWrite
                                      ? () => action(revision, 'review',
                                          decision: 'reject')
                                      : null,
                                  child: const Text('审核驳回')),
                            ],
                          ]),
                        ],
                      ))),
            if (model.versions != null)
              _Pagination(
                  page: model.versions!.page,
                  total: model.versions!.total,
                  hasNext: model.versions!.hasNext,
                  enabled: !model.loading && !model.busy,
                  move: (page) => model.load(page: page)),
          ]),
        ),
      );
}

class _CompanySelection {
  final bool enabled;
  final int? revision;
  const _CompanySelection(this.enabled, this.revision);
}

class _CompanyDialog extends StatefulWidget {
  final CapabilityItem item;
  const _CompanyDialog({required this.item});
  @override
  State<_CompanyDialog> createState() => _CompanyDialogState();
}

class _CompanyDialogState extends State<_CompanyDialog> {
  late bool enabled;
  int? selected;
  @override
  void initState() {
    super.initState();
    enabled = widget.item.enabled == true;
    // 不自动勾选平台推荐，企业启用/切版必须本人明确选定。
    selected = widget.item.selectedRevision;
  }

  @override
  Widget build(BuildContext context) {
    final item = widget.item;
    final platformAvailable = {'published', 'approved'}.contains(item.status);
    final options = <int>{
      if (item.selectedRevision != null) item.selectedRevision!,
      if (item.activeRevision != null) item.activeRevision!
    };
    return AlertDialog(
      title: Text('企业设置 · ${item.title}'),
      content: SingleChildScrollView(
          child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
              '平台推荐：${_version(item.activeRevision)}\n企业当前固定：${_version(item.selectedRevision)}'),
          const Text('选择仅影响本企业。平台发布不会自动升级；停用后保留原版本供追溯。'),
          if (!platformAvailable) const Text('平台已停用或尚未发布，目前只能关闭企业授权。'),
          SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('企业启用'),
              value: enabled,
              onChanged: (value) {
                if (!value || platformAvailable) {
                  setState(() => enabled = value);
                }
              }),
          if (enabled && platformAvailable && options.isNotEmpty)
            DropdownButtonFormField<int>(
              initialValue: selected,
              isExpanded: true,
              decoration: const InputDecoration(labelText: '明确选择固定版本'),
              items: [
                for (final version in options)
                  DropdownMenuItem(
                      value: version,
                      child: Text(
                          'v$version${version == item.selectedRevision ? ' · 企业当前' : ''}${version == item.activeRevision ? ' · 平台推荐' : ''}'))
              ],
              onChanged: (value) => setState(() => selected = value),
            ),
          if (item.kind == CapabilityKind.mcp)
            const Text('此处只保存登记授权，不开启 MCP 执行。'),
        ],
      )),
      actions: [
        TextButton(
            onPressed: () => Navigator.pop(context), child: const Text('取消')),
        FilledButton(
            onPressed: enabled && (!platformAvailable || selected == null)
                ? null
                : () => Navigator.pop(
                    context, _CompanySelection(enabled, selected)),
            child: const Text('保存企业设置')),
      ],
    );
  }
}

String _version(int? value) => value == null ? '未设置' : 'v$value';
String _stateLabel(String value) =>
    const {
      'draft': '草稿',
      'pending': '待审核',
      'published': '已发布',
      'approved': '已批准',
      'rejected': '已驳回',
      'disabled': '已停用',
    }[value] ??
    '状态待核对';

class _ErrorNotice extends StatelessWidget {
  final String text;
  final VoidCallback retry;
  final bool enabled;
  const _ErrorNotice(this.text, this.retry, {required this.enabled});
  @override
  Widget build(BuildContext context) => Padding(
      padding: const EdgeInsets.symmetric(vertical: 16),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text(text,
            style: TextStyle(color: Theme.of(context).colorScheme.error)),
        TextButton(
            onPressed: enabled ? retry : null, child: const Text('刷新并重新核对')),
      ]));
}

class _Pagination extends StatelessWidget {
  final int page, total;
  final bool hasNext, enabled;
  final void Function(int) move;
  const _Pagination(
      {required this.page,
      required this.total,
      required this.hasNext,
      required this.enabled,
      required this.move});
  @override
  Widget build(BuildContext context) => Wrap(
          spacing: 12,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            Text('第 $page 页 · 共 $total 条'),
            TextButton(
                onPressed: enabled && page > 1 ? () => move(page - 1) : null,
                child: const Text('上一页')),
            TextButton(
                onPressed: enabled && hasNext ? () => move(page + 1) : null,
                child: const Text('下一页'))
          ]);
}
