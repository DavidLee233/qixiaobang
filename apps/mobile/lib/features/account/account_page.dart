// SDK 3.50 的迁移提示不影响标准 Material 兼容入口；保持官方 Flutter API。
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/api.dart';
import '../../core/app_theme.dart';
import '../../core/phone_list_page.dart';
import '../auth/access_page.dart';
import 'phone_account.dart';
import '../../core/resource.dart';
import '../../core/widgets.dart';
import '../company/company_page.dart';
import 'profile_page.dart';
import 'diagnostics_page.dart';
import '../releases/release_model.dart';
import '../releases/release_page.dart';
import '../model_admin/model_admin_page.dart';
import '../capability_admin/capability_admin_page.dart';
import 'account_model.dart';
import 'workspace_pages.dart';
import 'topic_candidates.dart';
import 'topic_status.dart';
import 'intelligence_automation_page.dart';
import 'intelligence_association_page.dart';
import '../commerce/commerce_repository.dart';
import '../commerce/commerce_pages.dart';
import '../tasks/tasks_page.dart';

class AccountPage extends StatefulWidget {
  final Repository repository;
  final Session session;
  const AccountPage({
    super.key,
    required this.repository,
    required this.session,
  });

  @override
  State<AccountPage> createState() => _AccountState();
}

class _AccountState extends State<AccountPage> {
  Repository get repository => widget.repository;
  Session get session => widget.session;
  // 列表页负责首次读取和销毁；父组件更新时不另建统计模型。
  late final accountModel = AccountModel(repository);

  void open(BuildContext c, Widget page) =>
      Navigator.push(c, MaterialPageRoute<void>(builder: (_) => page));

  @override
  Widget build(BuildContext context) => mainListPage(
        title: '我的企小帮',
        model: accountModel,
        content: (c, m) {
          Future<void> edit() async {
            await Navigator.push(
              c,
              MaterialPageRoute<bool>(
                builder: (_) =>
                    ProfilePage(repository: CommerceRepository(repository.api)),
              ),
            );
            await m.load();
          }

          Widget tile(String label, IconData icon, VoidCallback onTap,
                  {String? subtitle, bool commerce = false}) =>
              ListTile(
                leading: phoneHost ? Icon(icon, size: 21) : null,
                title: Text(label),
                subtitle: subtitle == null ? null : Text(subtitle),
                trailing: phoneHost || commerce
                    ? const Icon(Icons.chevron_right)
                    : null,
                onTap: onTap,
              );

          final commerce = [
            for (final item in const {
              '帮豆与容量': Icons.account_balance_wallet_outlined,
              '订阅套餐': Icons.workspace_premium_outlined,
              '订阅记录': Icons.history_rounded,
              '账单': Icons.receipt_long_outlined,
              '帮豆明细': Icons.toll_outlined,
              '额度批次': Icons.layers_outlined,
              '推荐有礼': Icons.card_giftcard_outlined,
            }.entries)
              tile(
                  item.key,
                  item.value,
                  () => open(
                        c,
                        CommercePage(
                            repository: CommerceRepository(repository.api),
                            section: item.key),
                      ),
                  commerce: true),
          ];
          final workspace = [
            tile(
                '商业主体资料',
                Icons.business_outlined,
                () => open(
                      c,
                      DataPage(
                        title: '商业主体',
                        model: ResourceModel(repository, '/company'),
                        content: (c, m) => Column(
                          children: [
                            Details(m.data),
                            FilledButton(
                              onPressed: () => open(
                                c,
                                CompanyWizard(
                                  repository: repository,
                                  vault: session.vault,
                                ),
                              ),
                              child: const Text('更新四步资料'),
                            ),
                          ],
                        ),
                      ),
                    ),
                subtitle: '概要与四步草稿'),
            tile(
                '文件与上传管理',
                Icons.folder_open_outlined,
                () => open(
                      c,
                      FilesPage(repository: CommerceRepository(repository.api)),
                    )),
            tile(
                '情报哨兵',
                Icons.radar_outlined,
                () => open(
                      c,
                      WorkspaceCollection(
                          repository: repository, kind: 'intelligence'),
                    )),
            tile(
                '我的分享',
                Icons.ios_share_outlined,
                () => open(
                      c,
                      WorkspaceCollection(
                          repository: repository, kind: 'shares'),
                    )),
          ];
          final settings = [
            AccountAccessTile(session: widget.session),
            tile(
                '设置',
                Icons.settings_outlined,
                () => open(
                      c,
                      SettingsPage(repository: repository, session: session),
                    )),
          ];
          if (phoneHost) {
            return Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  PhoneAccountSummary(model: accountModel, edit: edit),
                  PhoneAccountGroup('帮豆与订阅', commerce),
                  PhoneAccountGroup('企业与资料', workspace),
                  PhoneAccountGroup('账号与设置', settings),
                ]);
          }
          return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Card(
                    child: ListTile(
                  leading:
                      const CircleAvatar(child: Icon(Icons.person_outline)),
                  title: Text('${m.data['nickname'] ?? '个人资料'}'),
                  subtitle: const Text('点击编辑头像、昵称与性别'),
                  trailing: const Icon(Icons.chevron_right),
                  onTap: edit,
                )),
                Builder(builder: (c) {
                  final account = m as AccountModel;
                  String point(String key) =>
                      account.points is Map && account.points[key] is int
                          ? '${account.points[key]}'
                          : '暂不可用';
                  final completion = account.company is Map
                      ? account.company['completeness']
                      : null;
                  return Card(
                      child: Padding(
                          padding: const EdgeInsets.all(16),
                          child: Column(
                              crossAxisAlignment: CrossAxisAlignment.stretch,
                              children: [
                                if (account.statsLoading)
                                  const LinearProgressIndicator(),
                                Text('已消耗帮豆：${point('consumed_points')}'),
                                Text('剩余帮豆：${point('available_points')}'),
                                Text('总发放帮豆：${account.totalPoints ?? '暂不可用'}'),
                                Text(
                                    '企业资料完成度：${completion is int ? '$completion%' : '暂不可用'}'),
                                const Text(
                                    '总发放含过期批次；剩余以服务端有效额度为准。企业完成度按已发布资料计算。'),
                                if (account.pointsError != null ||
                                    account.companyError != null ||
                                    account.totalError != null)
                                  TextButton(
                                      onPressed: () => m.load(),
                                      child: const Text('重试首页统计')),
                              ])));
                }),
                ...commerce,
                const Divider(),
                ...workspace,
                ...settings,
              ]);
        },
      );
}

class WorkspaceCollection extends StatefulWidget {
  final Repository repository;
  final String kind;
  const WorkspaceCollection({
    super.key,
    required this.repository,
    required this.kind,
  });
  @override
  State<WorkspaceCollection> createState() => _CollectionState();
}

class _CollectionState extends State<WorkspaceCollection> {
  String filter = '';
  @override
  Widget build(BuildContext context) {
    final shares = widget.kind == 'shares';
    return DataPage(
      key: ValueKey((widget.kind, widget.repository)),
      title: shares ? '我的分享' : '情报哨兵',
      model: shares
          ? ResourceModel(widget.repository, '/shares')
          : TopicListModel(widget.repository),
      content: (c, m) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (shares)
            Wrap(
              spacing: 8,
              children: [
                for (final e in const {
                  '': '全部',
                  'active': '有效',
                  'revoked': '已撤销',
                  'expired': '已过期',
                }.entries)
                  ChoiceChip(
                    label: Text(e.value),
                    selected: filter == e.key,
                    onSelected: (_) {
                      setState(() => filter = e.key);
                      m.load(filter: {'status': filter});
                    },
                  ),
              ],
            )
          else ...[
            const Text(
                '启用关注方向和情报总开关后，可手动选择来源扫描，或另行确认公开关键词进行定时扫描。自动联网需部署就绪；云推送尚未启用。'),
            OutlinedButton(
              onPressed: () => Navigator.push(
                c,
                MaterialPageRoute<void>(
                    builder: (_) => IntelligenceAutomationPage(
                        repository: widget.repository)),
              ),
              child: const Text('公开关键词与定时扫描'),
            ),
            OutlinedButton(
              key: const ValueKey('intelligence-association-entry'),
              onPressed: () => Navigator.push(
                c,
                MaterialPageRoute<void>(
                    builder: (_) => IntelligenceAssociationPage(
                        repository: widget.repository)),
              ),
              child: const Text('情报关联与变化规则'),
            ),
            OutlinedButton(
              onPressed: () => Navigator.push(
                c,
                MaterialPageRoute<void>(
                    builder: (_) => TasksPage(
                        repository: widget.repository, kind: 'intelligence')),
              ),
              child: const Text('扫描记录与新建扫描'),
            ),
            FilledButton(
              onPressed: () async {
                await Navigator.push(
                  c,
                  MaterialPageRoute<bool>(
                    builder: (_) => FieldsPage(
                      title: '添加关注方向',
                      fields: const {'text': '关注方向'},
                      submit: (v) async {
                        await m.mutate('POST', m.path, {...v, 'enabled': true});
                      },
                    ),
                  ),
                );
                await m.load();
              },
              child: const Text('添加关注方向'),
            ),
            TextButton(
              onPressed: () => Navigator.push(
                c,
                MaterialPageRoute<void>(
                  builder: (_) =>
                      NotificationsPage(repository: widget.repository),
                ),
              ),
              child: const Text('查看推送记录'),
            ),
            TextButton(
              onPressed: m.saving
                  ? null
                  : () async {
                      await Navigator.push(
                        c,
                        MaterialPageRoute<void>(
                          builder: (_) => IntelligenceSettingsPage(
                              repository: m.repository),
                        ),
                      );
                      // 关闭任一开关会清空待确认项，返回时重新核对服务端列表。
                      if (c.mounted) await m.load();
                    },
              child: const Text('总开关与授权设置'),
            ),
            if (m is TopicListModel) TopicCandidates(m),
          ],
          if (rows(m.data).isEmpty)
            const Padding(padding: EdgeInsets.all(32), child: Text('暂无记录')),
          for (final row in rows(m.data))
            Card(
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: Column(
                  children: [
                    Details(row),
                    Row(
                      children: [
                        if (!shares)
                          TextButton(
                            onPressed: TopicStatus.fromWire(row['status'])
                                        .enabled ==
                                    null
                                ? null
                                : () async {
                                    await Navigator.push(
                                      c,
                                      MaterialPageRoute<bool>(
                                        builder: (_) => FieldsPage(
                                          title: '编辑关注方向',
                                          fields: const {'text': '关注方向'},
                                          initial: row,
                                          submit: (v) async {
                                            await m.mutate(
                                              'PUT',
                                              '${m.path}/${row['id']}',
                                              {
                                                ...v,
                                                'version': row['version'],
                                                'enabled': TopicStatus.fromWire(
                                                        row['status'])
                                                    .enabled,
                                              },
                                            );
                                          },
                                        ),
                                      ),
                                    );
                                    await m.load();
                                  },
                            child: const Text('编辑'),
                          ),
                        TextButton(
                          onPressed: !shares &&
                                  TopicStatus.fromWire(row['status']).enabled ==
                                      null
                              ? null
                              : () async {
                                  try {
                                    if (shares) {
                                      if (!await confirm(
                                          c, '撤销分享', '撤销后链接无法继续读取。')) {
                                        return;
                                      }
                                      await m.mutate(
                                        'POST',
                                        '${m.path}/${row['id']}/revoke',
                                        {},
                                      );
                                    } else {
                                      await m.mutate(
                                        'PUT',
                                        '${m.path}/${row['id']}',
                                        {
                                          'version': row['version'],
                                          'text': row['text'],
                                          'enabled': TopicStatus.fromWire(
                                                      row['status'])
                                                  .enabled ==
                                              false,
                                        },
                                      );
                                    }
                                    await m.load();
                                  } catch (e) {
                                    if (c.mounted) inform(c, '$e');
                                  }
                                },
                          child: Text(
                            shares
                                ? '撤销'
                                : TopicStatus.fromWire(row['status'])
                                    .actionLabel,
                          ),
                        ),
                        if (!shares)
                          TextButton(
                            onPressed: () async {
                              if (!await confirm(c, '删除方向', '删除后不再关注此方向。')) {
                                return;
                              }
                              try {
                                await m.mutate(
                                  'DELETE',
                                  '${m.path}/${row['id']}?version=${row['version']}',
                                  {},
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
            ),
        ],
      ),
    );
  }
}

class SettingsPage extends StatelessWidget {
  final Repository repository;
  final Session session;
  const SettingsPage({
    super.key,
    required this.repository,
    required this.session,
  });
  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('设置')),
        body: ListView(
          padding: const EdgeInsets.all(20),
          children: [
            for (final e in const {'terms': '用户协议', 'privacy': '隐私政策'}.entries)
              ListTile(
                title: Text(e.value),
                onTap: () => Navigator.push(
                  context,
                  MaterialPageRoute<void>(
                    builder: (_) => DataPage(
                      title: e.value,
                      model:
                          ResourceModel(repository, '/settings/legal/${e.key}'),
                      content: (c, m) => Details(m.data),
                    ),
                  ),
                ),
              ),
            ListTile(
                title: const Text('投诉与建议'),
                onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute<void>(
                        builder: (_) =>
                            FeedbackRecordsPage(repository: repository)))),
            ListTile(
              title: const Text('主动提交运行诊断'),
              subtitle: const Text('先预览技术事件，确认后提交，不采集历史日志'),
              onTap: () => Navigator.push(
                context,
                MaterialPageRoute<void>(
                  builder: (_) => DiagnosticsPage(repository: repository),
                ),
              ),
            ),
            ListTile(
                title: const Text('同意记录与处理授权'),
                onTap: () => Navigator.push(
                    context,
                    MaterialPageRoute<void>(
                        builder: (_) => DataPage(
                            title: '处理授权',
                            model:
                                ResourceModel(repository, '/settings/consent'),
                            content: (c, m) => Column(children: [
                                  Details(m.data),
                                  FilledButton(
                                      onPressed: () async {
                                        if (!await confirm(c, '确认处理授权',
                                            '请先阅读用户协议和隐私政策，确认接受当前内测版本。')) {
                                          return;
                                        }
                                        try {
                                          await m.mutate('PUT', m.path, {
                                            'version': m.data['version'],
                                            'legal_version':
                                                'phase-02-2026-12-21'
                                          });
                                          await m.load();
                                        } catch (e) {
                                          if (c.mounted) inform(c, '$e');
                                        }
                                      },
                                      child: const Text('确认同意'))
                                ]))))),
            ListTile(
              title: const Text('撤回隐私同意'),
              subtitle: const Text('停止相关处理，清理本地会话'),
              onTap: () async {
                if (!await confirm(
                    context, '撤回同意', '撤回后停止相应处理和第三方外发，并退出本地账号。')) {
                  return;
                }
                try {
                  await repository
                      .write('POST', '/settings/consent/withdraw', {});
                  await session.clear();
                } catch (e) {
                  if (context.mounted) inform(context, '$e');
                }
              },
            ),
            ListTile(
              title: const Text('注销账号'),
              subtitle: const Text('申请异步清理，不表示数据已立即删除'),
              onTap: () async {
                if (!await confirm(
                  context,
                  '申请注销账号',
                  '将请求删除私有数据、撤销分享并停止任务。企业所有者可能需要先移交企业。确认继续？',
                )) {
                  return;
                }
                if (context.mounted) {
                  await Navigator.push(
                    context,
                    MaterialPageRoute<bool>(
                      builder: (_) => FieldsPage(
                        title: '确认注销身份',
                        fields: const {'confirmation_password': '当前密码'},
                        submit: (v) async {
                          await repository.write(
                            'POST',
                            '/settings/account-deletion',
                            v,
                          );
                          await session.clear();
                        },
                      ),
                    ),
                  );
                }
              },
            ),
            ListTile(
              title: const Text('退出登录'),
              onTap: () async {
                try {
                  await session.logout();
                } catch (e) {
                  if (context.mounted) inform(context, '$e');
                }
              },
            ),
            ListTile(
                title: const Text('版本与更新'),
                subtitle: Text(releaseHint),
                trailing: const Icon(Icons.chevron_right),
                onTap: () {
                  final shared = ReleaseScope.maybeOf(context);
                  Navigator.push(
                      context,
                      MaterialPageRoute<void>(
                          builder: (_) => ReleasePage(
                              model: shared ??
                                  ReleaseModel(ReleaseRepository(() =>
                                      repository.api.dio.options.baseUrl)),
                              ownsModel: shared == null)));
                }),
            ModelAdminEntry(session: session),
            CapabilityAdminEntry(session: session),
            const ListTile(title: Text('企小帮'), subtitle: Text('企业经营决策工作台')),
          ],
        ),
      );
}
