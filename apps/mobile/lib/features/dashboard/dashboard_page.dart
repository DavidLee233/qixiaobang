// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import '../../core/app_theme.dart';
import '../../core/resource.dart';
import '../account/workspace_pages.dart' show intelligenceTaskDetail;
import '../actions/action_detail_page.dart';
import '../actions/review_page.dart';
import '../matters/matter_detail_page.dart';
import '../matters/matter_widgets.dart';
import '../metrics/metrics_page.dart';
import '../metrics/metric_repository.dart' show risks;
import 'dashboard_model.dart';
import 'dashboard_section.dart';

void openDashboard(BuildContext context, Repository repository,
    {required bool admin}) {
  if (!admin) return;
  final service = DashboardRepository(repository, admin: admin);
  Navigator.push(
      context, MaterialPageRoute<void>(builder: (_) => DashboardPage(service)));
}

class DashboardPage extends StatefulWidget {
  final DashboardRepository repository;
  const DashboardPage(this.repository, {super.key});
  @override
  State<DashboardPage> createState() => _DashboardPageState();
}

class _DashboardPageState extends State<DashboardPage>
    with WidgetsBindingObserver {
  late DashboardModel model;
  final anchors = {
    for (final section in DashboardSection.values) section: GlobalKey()
  };

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    model = DashboardModel(widget.repository)..refresh();
  }

  @override
  void didUpdateWidget(DashboardPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.repository != oldWidget.repository) {
      model.dispose();
      model = DashboardModel(widget.repository)..refresh();
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed &&
        ModalRoute.of(context)?.isCurrent == true) {
      model.refresh();
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    model.dispose();
    super.dispose();
  }

  void _jump(DashboardSection section) {
    final anchor = anchors[section]!.currentContext;
    if (anchor != null && model.check()) {
      Scrollable.ensureVisible(anchor,
          duration: const Duration(milliseconds: 240), curve: Curves.easeOut);
    }
  }

  /// 每次只打开一个原页面。待审批和逾期按当前版本操作；复盘的版本号是
  /// 行动版本，并非复盘草稿版本。返回后五个分区和健康度一并重新授权。
  Future<void> _open([DashboardSection? section, DashboardItem? item]) async {
    if (!model.check() || ModalRoute.of(context)?.isCurrent != true) return;
    final repo = widget.repository;
    final page = switch (section) {
      null => MetricsPage(repo.metrics),
      DashboardSection.approvals =>
        MatterDetailPage(repo.matters, id: item!.id),
      DashboardSection.overdue =>
        ActionDetailPage.existing(repo.actions, item!.id),
      DashboardSection.risks => MetricPage(repo.metrics, item!.id),
      DashboardSection.intelligence =>
        intelligenceTaskDetail(repo.session, item!.id),
      DashboardSection.reviews =>
        ReviewPage.dashboard(repo.actions, item!.id, item.version),
    };
    await Navigator.push(
        context, MaterialPageRoute<void>(builder: (_) => page));
    if (mounted && widget.repository == repo) await model.refresh();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
      listenable: model,
      builder: (_, __) {
        final data = model.data;
        return Scaffold(
            appBar: AppBar(title: const Text('老板驾驶舱'), actions: [
              if (model.active)
                IconButton(
                    tooltip: '刷新驾驶舱',
                    onPressed: model.loading ? null : model.refresh,
                    icon: const Icon(Icons.refresh)),
            ]),
            body: SafeArea(
              child: !model.active
                  ? const Center(child: Text('登录已变化，请重新打开驾驶舱'))
                  : data == null
                      ? Center(
                          child: model.loading
                              ? const CircularProgressIndicator()
                              : Padding(
                                  padding: const EdgeInsets.all(20),
                                  child: MatterError(model.error ?? '驾驶舱暂不可用',
                                      retry: model.refresh)))
                      : RefreshIndicator(
                          onRefresh: model.refresh,
                          child: SingleChildScrollView(
                              key: PageStorageKey(widget.repository),
                              physics: const AlwaysScrollableScrollPhysics(),
                              child: Center(
                                  child: ConstrainedBox(
                                      constraints:
                                          const BoxConstraints(maxWidth: 1180),
                                      child: Padding(
                                          padding: EdgeInsets.all(
                                              MediaQuery.sizeOf(context).width <
                                                      600
                                                  ? 14
                                                  : 24),
                                          child: _content(data)))))),
            ));
      });

  Widget _content(DashboardSnapshot data) =>
      LayoutBuilder(builder: (context, box) {
        const gap = 16.0;
        final narrow =
            box.maxWidth < MediaQuery.textScalerOf(context).scale(760);
        return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _Health(data, open: _open),
              const SizedBox(height: 14),
              Wrap(spacing: 8, runSpacing: 4, children: [
                for (final section in DashboardSection.values)
                  ActionChip(
                      label: Text(
                          '${section.label} ${data.pages[section]!.total}'),
                      onPressed: () => _jump(section)),
              ]),
              const SizedBox(height: 14),
              Wrap(spacing: gap, runSpacing: gap, children: [
                for (final section in DashboardSection.values)
                  SizedBox(
                      key: anchors[section],
                      width: narrow || section == DashboardSection.reviews
                          ? box.maxWidth
                          : (box.maxWidth - gap) / 2,
                      child: DashboardPanel(
                          model, section, data.pages[section]!,
                          open: (item) => _open(section, item))),
              ]),
            ]);
      });
}

class _Health extends StatelessWidget {
  final DashboardSnapshot data;
  final VoidCallback open;
  const _Health(this.data, {required this.open});
  @override
  Widget build(BuildContext context) {
    final time = dashboardBeijingTime(data.asOf).substring(11);
    final empty = data.counts.values.every((count) => count == 0);
    return Material(
        color: PhoneColors.ink,
        borderRadius: BorderRadius.circular(18),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
            onTap: open,
            child: Padding(
                padding: const EdgeInsets.all(18),
                child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Wrap(
                          spacing: 12,
                          runSpacing: 6,
                          alignment: WrapAlignment.spaceBetween,
                          children: [
                            Text('${data.businessDate} · 北京时间 $time',
                                style: const TextStyle(
                                    color: Colors.white70, fontSize: 13)),
                            const Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Text('经营指标',
                                      style:
                                          TextStyle(color: PhoneColors.light)),
                                  Icon(Icons.arrow_forward_rounded,
                                      color: PhoneColors.light, size: 18),
                                ]),
                          ]),
                      const SizedBox(height: 10),
                      Text(
                          '企业健康度 · ${empty ? '暂无指标' : risks[data.overall] ?? '待核对'}',
                          style: const TextStyle(
                              color: Colors.white,
                              fontSize: 21,
                              fontWeight: FontWeight.w600)),
                      const SizedBox(height: 16),
                      LayoutBuilder(builder: (_, box) {
                        final columns = box.maxWidth >=
                                MediaQuery.textScalerOf(context).scale(400)
                            ? 4
                            : 2;
                        return Wrap(runSpacing: 10, children: [
                          for (final entry in data.counts.entries)
                            SizedBox(
                                width: box.maxWidth / columns,
                                child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: [
                                      Text('${entry.value}',
                                          style: TextStyle(
                                              color: switch (entry.key) {
                                                'critical' =>
                                                  const Color(0xffffada3),
                                                'warning' => PhoneColors.light,
                                                'healthy' =>
                                                  const Color(0xff9bdabe),
                                                _ => Colors.white,
                                              },
                                              fontSize: 24,
                                              fontWeight: FontWeight.w600)),
                                      Text(risks[entry.key]!,
                                          style: const TextStyle(
                                              color: Colors.white70,
                                              fontSize: 13)),
                                    ])),
                        ]);
                      }),
                    ]))));
  }
}
