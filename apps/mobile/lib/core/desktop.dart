import 'package:flutter/foundation.dart';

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
