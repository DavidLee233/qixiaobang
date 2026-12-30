/// 关注方向读接口以 status 返回状态，写接口以 enabled 接收目标状态。
/// 未知状态不猜测为停用；界面应禁止编辑/启停，避免误开启已有方向。
enum TopicStatus {
  active(true, '停用'),
  disabled(false, '启用'),
  unknown(null, '状态待确认');

  final bool? enabled;
  final String actionLabel;
  const TopicStatus(this.enabled, this.actionLabel);

  static TopicStatus fromWire(dynamic value) => switch (value) {
        'active' => active,
        'disabled' => disabled,
        _ => unknown,
      };
}
