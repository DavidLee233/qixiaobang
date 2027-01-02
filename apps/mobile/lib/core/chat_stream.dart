import 'dart:async';
import 'dart:convert';

import 'package:dio/dio.dart';

import 'api.dart';

/// SSE 只读传输，不重放发送请求。逐字节 UTF-8 边界由转换器处理，
/// 逐行上限和累计连接上限防止服务异常导致无界内存增长。
Stream<Json> decodeChatStream(Stream<List<int>> bytes) async* {
  var total = 0, lineSize = 0, eventSize = 0;
  final bounded = bytes.map((chunk) {
    total += chunk.length;
    if (total > 8 * 1024 * 1024) throw ApiFailure('接收内容过多，请刷新同一任务');
    for (final byte in chunk) {
      if (byte == 10 || byte == 13) {
        lineSize = 0;
      } else if (++lineSize > 2 * 1024 * 1024) {
        throw ApiFailure('接收格式异常，请刷新同一任务');
      }
    }
    return chunk;
  });
  var event = '';
  final data = <String>[];
  await for (final line
      in utf8.decoder.bind(bounded).transform(const LineSplitter())) {
    if (line.isEmpty) {
      if (event == 'invalidated') throw ApiFailure('登录或资料已变化，请重新读取任务');
      if (event == 'snapshot' && data.isNotEmpty) {
        final value = jsonDecode(data.join('\n'));
        if (value is! Map<String, dynamic> ||
            value['id'] is! String ||
            value['version'] is! int ||
            value['version'] < 0) {
          throw ApiFailure('接收格式异常，请刷新同一任务');
        }
        yield value;
      }
      if (event == 'closed') return;
      event = '';
      data.clear();
      eventSize = 0;
    } else if (!line.startsWith(':')) {
      eventSize += line.length;
      if (eventSize > 2 * 1024 * 1024) throw ApiFailure('接收格式异常，请刷新同一任务');
      if (line.startsWith('event:')) event = line.substring(6).trim();
      if (line.startsWith('data:')) data.add(line.substring(5).trimLeft());
    }
  }
  // 未结束的末帧不补齐、不当成完成；调用方只读刷新原任务。
}

/// 仅网络传输故障允许有界重连。失权、错误帧及任务不符不能降级为自动重试。
class ChatStreamDisconnected extends ApiFailure {
  ChatStreamDisconnected() : super('接收中断，请刷新同一任务');
}

extension ChatStreamApi on Api {
  Stream<Json> watchChat(String id, int after, CancelToken cancel) async* {
    final originalToken = token;
    final endpoint = dio.options.baseUrl;
    try {
      final response = await dio.get<ResponseBody>(
        '/chat-runs/${Uri.encodeComponent(id)}/stream',
        queryParameters: {'after': after},
        cancelToken: cancel,
        options: Options(responseType: ResponseType.stream, extra: const {
          'chatStream': true
        }, headers: {
          'Accept': 'text/event-stream',
          if (originalToken != null) 'Authorization': 'Bearer $originalToken',
        }),
      );
      if (response.statusCode != 200 ||
          (response.headers.value('content-type') ?? '')
                  .split(';')
                  .first
                  .trim()
                  .toLowerCase() !=
              'text/event-stream' ||
          response.data == null) {
        throw ApiFailure('流式服务暂不可用，请刷新同一任务');
      }
      await for (final value in decodeChatStream(response.data!.stream)) {
        if (cancel.isCancelled) return;
        if (sessionChanges != null) await checkStreamSession();
        if (token != originalToken ||
            dio.options.baseUrl != endpoint ||
            cancel.isCancelled) {
          return;
        }
        if (value['id'] != id) throw ApiFailure('接收任务不匹配');
        yield value;
      }
    } on DioException catch (error) {
      if (error.response?.statusCode == 401 && token == originalToken) {
        await onUnauthorized?.call();
      }
      if (cancel.isCancelled) return;
      if (const {
        DioExceptionType.connectionError,
        DioExceptionType.connectionTimeout,
        DioExceptionType.receiveTimeout,
      }.contains(error.type)) {
        throw ChatStreamDisconnected();
      }
      throw ApiFailure('接收中断，请刷新同一任务', status: error.response?.statusCode);
    }
  }
}
