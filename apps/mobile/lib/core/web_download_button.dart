import 'package:dio/dio.dart';
// ignore: deprecated_member_use
import 'package:flutter/material.dart';

import 'api.dart';
import 'private_download.dart';
import 'web_download.dart';

/// 每次点击只发一个授权请求。父页面用文件或历史记录作 key，
/// 列表刷新、撤权移除或关闭页面时销毁旧请求，不保留下载副本。
class WebDownloadButton extends StatefulWidget {
  final PrivateDownload file;
  final WebDownload browser;
  final bool Function()? authorized;
  const WebDownloadButton(this.file,
      {super.key, this.authorized, this.browser = const WebDownload()});

  @override
  State<WebDownloadButton> createState() => _WebDownloadButtonState();
}

class _WebDownloadButtonState extends State<WebDownloadButton> {
  CancelToken? _request;
  String? _message;

  @override
  void dispose() {
    _request?.cancel();
    super.dispose();
  }

  void _cancel() {
    _request?.cancel();
    setState(() {
      _request = null;
      _message = '已取消下载';
    });
  }

  Future<void> _start() async {
    if (_request != null) return;
    final file = widget.file, request = CancelToken();
    bool current() =>
        mounted &&
        _request == request &&
        ModalRoute.of(context)?.isCurrent == true;
    bool active() =>
        current() &&
        !request.isCancelled &&
        file.active &&
        (widget.authorized?.call() ?? true);
    setState(() {
      _request = request;
      _message = null;
    });
    try {
      if (!active()) throw ApiFailure('授权已变化，请重新打开页面。');
      final data = await file.read(request);
      if (!active()) return;
      final result =
          await widget.browser.deliver(file.name, data, active: active);
      if (active()) _message = result.message;
    } catch (error) {
      if (current()) {
        _message = error is ApiFailure ? error.message : '下载未完成，请检查浏览器设置。';
      }
    } finally {
      if (mounted && _request == request) setState(() => _request = null);
    }
  }

  @override
  Widget build(BuildContext context) => Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          TextButton(
              onPressed: _request == null ? _start : _cancel,
              child: Text(_request == null ? '授权下载' : '取消下载')),
          if (_message != null) Text(_message!),
        ],
      );
}
