import 'package:flutter/foundation.dart';

// 浏览器只复用宽屏排版，不启用原生文件、音频或系统快捷键。
const workspaceSidebarWidth = 840.0;
const workspaceColumnsWidth = 1200.0;
const browserChord = 'Alt+Shift+';

String searchShortcut({required bool browser, required bool mac}) => browser
    ? '${browserChord}K'
    : mac
        ? '⌘ K'
        : 'Ctrl K';

/// 原生桌面共用交互；浏览器有独立的文件与导航行为，不能只看操作系统。
bool get nativeDesktop =>
    !kIsWeb &&
    switch (defaultTargetPlatform) {
      TargetPlatform.windows ||
      TargetPlatform.linux ||
      TargetPlatform.macOS =>
        true,
      _ => false,
    };
