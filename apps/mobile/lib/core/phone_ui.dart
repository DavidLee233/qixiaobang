// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'app_theme.dart';

/// 只限定可阅读宽度与横屏安全区，纵向安全区由 AppBar 和工作区底栏处理。
/// 不在这里创建新的 Navigator 或数据模型，换方向时保留原来的滚动与筛选。
class PhoneSurface extends StatelessWidget {
  final Widget child;
  const PhoneSurface({super.key, required this.child});

  @override
  Widget build(BuildContext context) => Theme(
        data: phonePageTheme(Theme.of(context)),
        child: ColoredBox(
          color: PhoneColors.paper,
          child: SafeArea(
            top: false,
            bottom: false,
            child: Center(
              child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 680),
                child: child,
              ),
            ),
          ),
        ),
      );
}

class PhoneHeading extends StatelessWidget {
  final String text;
  const PhoneHeading(this.text, {super.key});

  @override
  Widget build(BuildContext context) => Semantics(
        header: true,
        child: Text(text, style: Theme.of(context).textTheme.titleLarge),
      );
}

/// 仅作装饰，文字与操作由正常布局撑开卡片，放大字体也不会被固定高度截断。
class PhoneBanner extends StatelessWidget {
  final Widget child;
  const PhoneBanner({super.key, required this.child});

  @override
  Widget build(BuildContext context) => ClipRRect(
        borderRadius: BorderRadius.circular(16),
        child: Material(
          color: PhoneColors.ink,
          child: Stack(children: [
            const Positioned.fill(
              child: IgnorePointer(child: CustomPaint(painter: _Landscape())),
            ),
            Padding(
              padding: MediaQuery.sizeOf(context).width < 360
                  ? const EdgeInsets.symmetric(vertical: 19, horizontal: 16)
                  : const EdgeInsets.all(22),
              child: child,
            ),
          ]),
        ),
      );
}

/// 与微信样板同一组日轮、飞鸟与等高线。保留右缘的圆形比例，长卡片只延长底纹。
class _Landscape extends CustomPainter {
  const _Landscape();

  @override
  void paint(Canvas canvas, Size size) {
    final w = size.width, h = size.height;
    final brush = Paint()..color = const Color(0x80d7bb7b);
    canvas.drawCircle(Offset(w - 34, 25), 11, brush);
    brush
      ..style = PaintingStyle.stroke
      ..strokeCap = StrokeCap.round
      ..strokeWidth = 1.1
      ..color = const Color(0x91dfc487);
    canvas.drawPath(
      Path()
        ..moveTo(w - 82, 31)
        ..relativeQuadraticBezierTo(4, -1, 7, 3)
        ..relativeQuadraticBezierTo(2, -5, 7, -5)
        ..moveTo(w - 62, 21)
        ..relativeQuadraticBezierTo(3, 0, 5, 2)
        ..relativeLineTo(4, -3),
      brush,
    );
    final ridge = Path()
      ..moveTo(-16, h - 13)
      ..quadraticBezierTo(w * .08, h - 24, w * .23, h - 12)
      ..cubicTo(w * .43, h + 3, w * .54, h - 13, w * .68, h - 19)
      ..cubicTo(w * .84, h - 27, w * .75, h - 55, w * .93, h - 70)
      ..quadraticBezierTo(w * .99, h - 80, w + 12, h - 104);
    brush.strokeWidth = .8;
    for (var i = 0; i < 13; i++) {
      brush.color = PhoneColors.light.withAlpha(90 - 5 * i);
      canvas.drawPath(ridge.shift(Offset(0, i * 3.2)), brush);
    }
  }

  @override
  bool shouldRepaint(_Landscape oldDelegate) => false;
}

/// 会议、报告和记忆共用选中语义；保持最小触控高度，视觉边界留出行间距。
class PhoneFilter extends StatelessWidget {
  final String label;
  final bool selected;
  final VoidCallback onTap;
  const PhoneFilter(
    this.label, {
    super.key,
    required this.selected,
    required this.onTap,
  });

  @override
  Widget build(BuildContext context) => Semantics(
        button: true,
        selected: selected,
        child: InkWell(
          borderRadius: BorderRadius.circular(10),
          onTap: onTap,
          child: Ink(
            padding: const EdgeInsets.symmetric(vertical: 5, horizontal: 10),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(10),
              color: selected ? PhoneColors.selected : Colors.transparent,
              border: Border.all(
                color:
                    selected ? PhoneColors.selected : const Color(0xffd0cbc1),
              ),
            ),
            child: ConstrainedBox(
              constraints: const BoxConstraints(minHeight: 34, minWidth: 32),
              child: Center(
                  child: Text(label,
                      style: TextStyle(
                        fontSize: 14,
                        color: selected
                            ? PhoneColors.selectedInk
                            : PhoneColors.ink,
                        fontWeight:
                            selected ? FontWeight.w600 : FontWeight.w400,
                      ))),
            ),
          ),
        ),
      );
}

enum PhoneTone { neutral, positive, attention, failure }

class PhoneBadge extends StatelessWidget {
  final String label;
  final PhoneTone tone;
  const PhoneBadge(this.label, this.tone, {super.key});

  @override
  Widget build(BuildContext context) {
    final (ink, fill) = switch (tone) {
      PhoneTone.positive => (PhoneColors.green, const Color(0xffe7f1eb)),
      PhoneTone.attention => (const Color(0xff855b29), const Color(0xfff7ebda)),
      PhoneTone.failure => (PhoneColors.danger, const Color(0xfffbece8)),
      PhoneTone.neutral => (const Color(0xff62666b), const Color(0xfff1f1ef)),
    };
    return DecoratedBox(
      decoration:
          BoxDecoration(color: fill, borderRadius: BorderRadius.circular(6)),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
        child: Text(label,
            style: TextStyle(
              color: ink,
              height: 1.5,
              fontSize: 12,
              fontWeight: FontWeight.w500,
            )),
      ),
    );
  }
}

class PhoneEmpty extends StatelessWidget {
  final IconData icon;
  final String message;
  const PhoneEmpty(this.icon, this.message, {super.key});

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 32, horizontal: 8),
        child: Column(children: [
          CircleAvatar(
            radius: 24,
            backgroundColor: PhoneColors.tint,
            child: Icon(icon, color: PhoneColors.link, size: 24),
          ),
          const SizedBox(height: 12),
          Text(message,
              textAlign: TextAlign.center,
              style:
                  const TextStyle(fontSize: 14, color: PhoneColors.secondary)),
        ]),
      );
}
