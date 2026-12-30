import '../../core/api.dart';
import '../../core/resource.dart';
import '../../core/remote_notifications.dart';

class PushCapabilities {
  final bool registrationReady;
  final Set<String> receiptModes;
  const PushCapabilities(this.registrationReady, this.receiptModes);

  /// 仅接受当前关闭真实推送的两种通道声明。受控合成组合根在密钥就绪时
  /// 返回 synthetic/true；unconfigured 必须为 false，不能把矛盾能力当作
  /// 登记许可。未知通道、真实开关或字段类型不符均失败关闭并要求刷新。
  factory PushCapabilities.parse(dynamic value) {
    if (value is! Map ||
        value['registration_ready'] is! bool ||
        !['unconfigured', 'synthetic'].contains(value['channel']) ||
        (value['channel'] == 'unconfigured' &&
            value['registration_ready'] != false) ||
        value['live_enabled'] != false ||
        value['receipt_modes'] is! List ||
        !(value['receipt_modes'] as List)
            .every((v) => ['received', 'opened'].contains(v))) {
      throw ApiFailure('通知能力响应无法确认，请刷新核对');
    }
    return PushCapabilities(value['registration_ready'] as bool,
        Set<String>.from(value['receipt_modes'] as List));
  }
}

/// 只映射公开设备字段；服务端即便误带 token 也不进入页面缓存。
class NotificationDevice {
  final String id, installationId, platform, channel, status;
  final int version;
  final String createdAt, updatedAt;
  const NotificationDevice(this.id, this.installationId, this.platform,
      this.channel, this.status, this.version, this.createdAt, this.updatedAt);
  factory NotificationDevice.parse(dynamic value) {
    if (value is! Map ||
        !notificationUuid(value['id']) ||
        !notificationUuid(value['installation_id']) ||
        !['android', 'ios'].contains(value['platform']) ||
        !['unconfigured', 'synthetic'].contains(value['channel']) ||
        !['active', 'revoked'].contains(value['status']) ||
        value['version'] is! int ||
        (value['version'] as int) < 0 ||
        value['created_at'] is! String ||
        value['updated_at'] is! String) {
      throw ApiFailure('设备响应无法确认，请刷新核对');
    }
    return NotificationDevice(
        value['id'] as String,
        value['installation_id'] as String,
        value['platform'] as String,
        value['channel'] as String,
        value['status'] as String,
        value['version'] as int,
        value['created_at'] as String,
        value['updated_at'] as String);
  }
}

const deliveryStateLabels = {
  'queued': '排队中：尚未发送',
  'sending': '发送中：尚无通道受理结果',
  'retry_wait': '等待重试：由服务端安排',
  'accepted': '通道已受理：不代表设备已收件',
  'unknown': '结果未知：请刷新核对，不代表失败或送达',
  'failed': '投递失败',
  'cancelled': '投递已取消',
};

class NotificationDelivery {
  final String id, deviceId, state;
  final int attempts, version;
  final String? nextAttemptAt, acceptedAt, receivedAt, openedAt;
  const NotificationDelivery(
      this.id,
      this.deviceId,
      this.state,
      this.attempts,
      this.version,
      this.nextAttemptAt,
      this.acceptedAt,
      this.receivedAt,
      this.openedAt);
  factory NotificationDelivery.parse(dynamic value) {
    if (value is! Map ||
        !notificationUuid(value['id']) ||
        !notificationUuid(value['device_id']) ||
        !deliveryStateLabels.containsKey(value['state']) ||
        value['attempts'] is! int ||
        (value['attempts'] as int) < 0 ||
        value['version'] is! int ||
        (value['version'] as int) < 0 ||
        value['receipt_evidence'] != 'client_reported' ||
        !['next_attempt_at', 'accepted_at', 'received_at', 'opened_at']
            .every((key) => value[key] == null || value[key] is String)) {
      throw ApiFailure('投递响应无法确认，请刷新核对');
    }
    return NotificationDelivery(
        value['id'] as String,
        value['device_id'] as String,
        value['state'] as String,
        value['attempts'] as int,
        value['version'] as int,
        value['next_attempt_at'] as String?,
        value['accepted_at'] as String?,
        value['received_at'] as String?,
        value['opened_at'] as String?);
  }
}

/// 所有请求绑定页面/原生监听创建时的身份与服务地址；观察到失效后永久
/// 关闭，切回原账号也不会复活。读写前后均校验，拒绝迟到响应及跨会话写入。
/// 服务端仍负责本人鉴权、版本 CAS 和回执幂等；客户端不传 owner/tenant。
class NotificationPushRepository {
  final Repository repository;
  final String? _token, _identity;
  final String _endpoint;
  bool _invalid = false;
  NotificationPushRepository(this.repository)
      : _token = repository.api.token,
        _identity = repository.api.recordingIdentity,
        _endpoint = repository.api.dio.options.baseUrl;

  bool get active {
    if (repository.api.token != _token ||
        repository.api.recordingIdentity != _identity ||
        repository.api.dio.options.baseUrl != _endpoint) {
      _invalid = true;
    }
    return !_invalid;
  }

  void invalidate() => _invalid = true;
  void _check() {
    if (!active) throw ApiFailure('账号或服务地址已变化，请返回后重新打开');
  }

  Future<dynamic> _get(String path) async {
    _check();
    final value = await repository.get(path);
    _check();
    return value;
  }

  Future<dynamic> _post(String path, Json body) async {
    _check();
    // 不重试写操作，令牌不进入 Repository 的任何成员/持久化存储。
    final value = await repository.write('POST', path, body);
    _check();
    return value;
  }

  Future<PushCapabilities> capabilities() async =>
      PushCapabilities.parse(await _get('/notifications/push-capabilities'));

  List<T> _items<T>(dynamic value, T Function(dynamic) parse) {
    if (value is! Map ||
        value['items'] is! List ||
        value['total'] is! int ||
        (value['total'] as int) < (value['items'] as List).length) {
      throw ApiFailure('通知列表响应无法确认，请刷新核对');
    }
    return (value['items'] as List).map(parse).toList(growable: false);
  }

  Future<List<NotificationDevice>> devices() async =>
      _items(await _get('/notifications/devices'), NotificationDevice.parse);

  Future<NotificationDevice> register(
      PushRegistration value, int version) async {
    if (PushRegistration.parse({
          'installation_id': value.installationId,
          'platform': value.platform,
          'channel': value.channel,
          'token': value.token
        }) ==
        null) {
      throw ApiFailure('原生登记信息不可用');
    }
    final device =
        NotificationDevice.parse(await _post('/notifications/devices', {
      'installation_id': value.installationId,
      'platform': value.platform,
      'channel': value.channel,
      'token': value.token,
      'permission': true,
      'version': version,
    }));
    if (device.installationId != value.installationId ||
        device.platform != value.platform ||
        device.channel != value.channel ||
        device.status != 'active') {
      throw ApiFailure('登记回执不匹配，请刷新设备核对');
    }
    return device;
  }

  Future<void> revoke(NotificationDevice seen) async {
    final value = NotificationDevice.parse(await _post(
        '/notifications/devices/${seen.id}/revoke', {'version': seen.version}));
    if (value.id != seen.id || value.status != 'revoked') {
      throw ApiFailure('撤销回执不匹配，请刷新设备核对');
    }
  }

  Future<List<NotificationDelivery>> deliveries(String notificationId) async {
    if (!notificationUuid(notificationId)) throw ApiFailure('通知编号不可用');
    return _items(await _get('/notifications/$notificationId/deliveries'),
        NotificationDelivery.parse);
  }

  /// 仅由原生事件协调器调用，不由列表遍历或详情/本地提醒操作调用。
  /// 同一 event_id 交给后端幂等；失败不补造事件、不自动重放或推断送达。
  Future<void> receipt(RemoteNotificationEvent event) async {
    if (![event.notificationId, event.deliveryId, event.deviceId, event.eventId]
            .every(notificationUuid) ||
        !['received', 'opened'].contains(event.state)) {
      throw ApiFailure('远程通知事件不可用');
    }
    final value = NotificationDelivery.parse(
        await _post('/notifications/deliveries/${event.deliveryId}/receipts', {
      'device_id': event.deviceId,
      'event_id': event.eventId,
      'state': event.state,
    }));
    if (value.id != event.deliveryId || value.deviceId != event.deviceId) {
      throw ApiFailure('远程通知回执不匹配');
    }
  }
}
