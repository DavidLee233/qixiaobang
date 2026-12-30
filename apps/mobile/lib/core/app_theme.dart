import 'package:flutter/foundation.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

/// 宽度只决定手机内容区排版，不用窗口宽度推断宿主或开启设备功能。
bool get phoneHost =>
    !kIsWeb &&
    (defaultTargetPlatform == TargetPlatform.android ||
        defaultTargetPlatform == TargetPlatform.iOS);

abstract final class PhoneColors {
  static const paper = Color(0xfffaf9f6);
  static const ink = Color(0xff24272d);
  static const secondary = Color(0xff696b70);
  static const line = Color(0xffe7e3dc);
  static const gold = Color(0xff967034);
  static const light = Color(0xffd7bb7b);
  static const action = Color(0xff88642e);
  static const link = Color(0xff805e2c);
  static const tint = Color(0xfff5ebd9);
  static const selected = Color(0xfff0e2c3);
  static const selectedInk = Color(0xff67491d);
  static const green = Color(0xff386859);
  static const danger = Color(0xffa13931);
}

/// 字体全部随包离线提供。正文无衬线，品牌/少数主标题使用衬线；
/// 子集未覆盖的罕见字符由平台系统字体回退，不发起网络字体请求。
ThemeData appTheme() {
  final base = ThemeData(
      useMaterial3: true,
      fontFamily: 'QxbSans',
      fontFamilyFallback: const ['sans-serif'],
      colorScheme: ColorScheme.fromSeed(seedColor: PhoneColors.gold),
      scaffoldBackgroundColor: PhoneColors.paper,
      inputDecorationTheme:
          const InputDecorationTheme(border: OutlineInputBorder()),
      cardTheme: const CardThemeData(elevation: 0));
  return base.copyWith(
      navigationBarTheme: phoneHost
          ? NavigationBarThemeData(
              height: 68,
              backgroundColor: const Color(0xfff5f1eb),
              elevation: 0,
              surfaceTintColor: Colors.transparent,
              indicatorColor: const Color(0xffebdbb9),
              iconTheme: WidgetStateProperty.resolveWith((states) =>
                  IconThemeData(size: 22, color: _navColor(states))),
              labelTextStyle: WidgetStateProperty.resolveWith((states) =>
                  TextStyle(
                      fontFamily: 'QxbSans',
                      fontSize: 12,
                      color: _navColor(states),
                      fontWeight: states.contains(WidgetState.selected)
                          ? FontWeight.w600
                          : FontWeight.w400)))
          : null,
      textTheme: base.textTheme.copyWith(
        headlineMedium: base.textTheme.headlineMedium?.copyWith(
            fontFamily: 'QxbSerif',
            fontFamilyFallback: const ['QxbSans', 'sans-serif'],
            fontWeight: FontWeight.w600,
            letterSpacing: 0.4),
      ),
      appBarTheme: AppBarTheme(
          titleTextStyle: base.textTheme.titleLarge
              ?.copyWith(fontFamily: 'QxbSans', fontWeight: FontWeight.w600)));
}

Color _navColor(Set<WidgetState> states) =>
    states.contains(WidgetState.selected)
        ? const Color(0xff60441f)
        : const Color(0xff57585c);

/// 仅在五个手机入口内部使用。详情、表单、管理路由和桌面沿用上层主题，
/// 尤其避免把首页的紧凑控件尺寸应用到长表单或系统对话框。
ThemeData phonePageTheme(ThemeData base) {
  const field = OutlineInputBorder(
    borderRadius: BorderRadius.all(Radius.circular(10)),
    borderSide: BorderSide(color: Color(0xffaea89c)),
  );
  final text = base.textTheme.apply(
    fontFamily: 'QxbSans',
    bodyColor: PhoneColors.ink,
    displayColor: PhoneColors.ink,
  );
  return base.copyWith(
    scaffoldBackgroundColor: PhoneColors.paper,
    colorScheme: base.colorScheme.copyWith(
      primary: PhoneColors.action,
      onPrimary: Colors.white,
      onSurface: PhoneColors.ink,
      onSurfaceVariant: PhoneColors.secondary,
      outlineVariant: PhoneColors.line,
      error: PhoneColors.danger,
    ),
    textTheme: text.copyWith(
      titleLarge: text.titleLarge
          ?.copyWith(fontSize: 22, height: 1.42, fontWeight: FontWeight.w500),
      titleMedium: text.titleMedium
          ?.copyWith(fontSize: 16, height: 1.5, fontWeight: FontWeight.w600),
      bodyLarge: text.bodyLarge?.copyWith(fontSize: 15, height: 1.55),
      bodyMedium: text.bodyMedium?.copyWith(fontSize: 15, height: 1.55),
      bodySmall: text.bodySmall
          ?.copyWith(fontSize: 12, height: 1.55, color: PhoneColors.secondary),
    ),
    appBarTheme: AppBarThemeData(
      backgroundColor: PhoneColors.paper,
      foregroundColor: PhoneColors.ink,
      surfaceTintColor: Colors.transparent,
      scrolledUnderElevation: 1,
      shadowColor: const Color(0x2637352f),
      centerTitle: false,
      titleSpacing: 20,
      toolbarHeight: 52,
      titleTextStyle: text.titleLarge?.copyWith(
          fontSize: 18, fontWeight: FontWeight.w600, letterSpacing: .3),
      actionsIconTheme: const IconThemeData(size: 22, color: PhoneColors.link),
    ),
    inputDecorationTheme: InputDecorationThemeData(
      filled: true,
      fillColor: Colors.white,
      contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      hintStyle: text.bodyMedium?.copyWith(color: PhoneColors.secondary),
      border: field,
      enabledBorder: field,
      focusedBorder: field.copyWith(
          borderSide: const BorderSide(color: PhoneColors.gold, width: 2)),
    ),
    dividerTheme:
        const DividerThemeData(color: PhoneColors.line, thickness: 1, space: 1),
    cardTheme: const CardThemeData(
      color: Colors.white,
      surfaceTintColor: Colors.transparent,
      elevation: 0,
      margin: EdgeInsets.zero,
      clipBehavior: Clip.antiAlias,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.all(Radius.circular(14)),
        side: BorderSide(color: PhoneColors.line),
      ),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        minimumSize: const Size(48, 46),
        padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 10),
        textStyle: text.labelLarge?.copyWith(fontWeight: FontWeight.w600),
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(
        foregroundColor: PhoneColors.link,
        minimumSize: const Size(48, 44),
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 8),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
      ),
    ),
    listTileTheme: ListTileThemeData(
      contentPadding: const EdgeInsets.symmetric(horizontal: 16),
      iconColor: PhoneColors.link,
      minLeadingWidth: 22,
      horizontalTitleGap: 12,
      titleTextStyle: text.bodyLarge
          ?.copyWith(fontSize: 15, fontWeight: FontWeight.w500, height: 1.5),
      subtitleTextStyle:
          text.bodySmall?.copyWith(color: PhoneColors.secondary, height: 1.55),
    ),
  );
}
