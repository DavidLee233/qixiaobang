import '../../core/api.dart';
import '../../core/resource.dart';

/// 首页聚合本人资料、商业摘要、额度批次和企业发布资料，权限仍由各 API 校验。
/// 摘要余额已排除过期额度；总发放量遍历批次的 total，不能把过期余额当成消费。
/// 各区独立失败，不以零值替代不可用数据；刷新代际和销毁保护避免迟到响应覆盖。
class AccountModel extends ResourceModel {
  dynamic points, company;
  int? totalPoints;
  Object? pointsError, companyError, totalError;
  bool statsLoading = false;
  int _statsGeneration = 0;
  AccountModel(Repository repository) : super(repository, '/profile');

  @override
  Future<void> load({Json? filter}) async {
    final generation = ++_statsGeneration;
    statsLoading = true;
    points = company = totalPoints = null;
    pointsError = companyError = totalError = null;
    Future<void> read(String path, void Function(dynamic) accept,
        void Function(Object) reject) async {
      try {
        final value = await repository.get(path);
        if (generation == _statsGeneration) accept(value);
      } catch (e) {
        if (generation == _statsGeneration) reject(e);
      }
    }

    Future<void> batches() async {
      try {
        int offset = 0, total = 0;
        while (generation == _statsGeneration) {
          final result = await repository
              .get('/commerce/batches', {'offset': offset, 'limit': 100});
          if (result is! List) throw ApiFailure('额度总数暂不可用');
          for (final batch in rows(result)) {
            if (batch['total'] is! int) throw ApiFailure('额度批次缺少总数');
            total += batch['total'] as int;
          }
          if (result.length < 100) {
            if (generation == _statsGeneration) totalPoints = total;
            return;
          }
          offset += 100;
        }
      } catch (e) {
        if (generation == _statsGeneration) totalError = e;
      }
    }

    await Future.wait([
      super.load(filter: filter),
      read('/commerce/summary', (v) => points = v, (e) => pointsError = e),
      read('/company', (v) => company = v, (e) => companyError = e),
      batches(),
    ]);
    if (generation == _statsGeneration) {
      statsLoading = false;
      signal();
    }
  }

  @override
  void dispose() {
    _statsGeneration++;
    super.dispose();
  }
}
