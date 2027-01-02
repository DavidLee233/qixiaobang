import 'dart:typed_data';

import 'package:dio/dio.dart';

import '../../core/api.dart';
import '../../core/meeting_audio.dart';
import '../../core/resource.dart';
import '../../core/private_identity_scope.dart';
import '../commerce/commerce_repository.dart';

/// 只使用服务端已签发的稳定主体和当前服务地址；不使用账号输入、昵称或令牌。
/// 原生再做 SHA-256 文件命名，明文服务地址和身份不写入文件或日志。
String? recordingDraftScope(Api api) => privateIdentityScope(api);

abstract interface class MeetingAudioBackend {
  bool get active;
  Future<WavClip> download(String taskId);
  Future<void> authorize(String taskId);
  Future<Json> upload(WavClip clip, void Function(double) progress);
  void resetUpload();
  void close();
}

/// 仅标记传输暂时中断。授权、容量、协议、证据不匹配均须停下由本人处理。
/// 只有长会议主动开启的自动上传可重试；普通音频和回听仍走原手动路径。
class RetryableAudioFailure extends AudioFailure {
  const RetryableAudioFailure() : super('音频请求暂未确认，请检查网络后重试。');
}

/// 绑定进入页面时的会话与地址，不允许旧录音随身份切换上传到另一个企业。
/// 一个录音在本页生命周期内使用同一申请键/文件ID；是否重试由上层的本次授权决定。
/// 上传和创建会议是两个独立确认，不因录音、试听或上传成功直接启动模型。
class MeetingAudioRepository implements MeetingAudioBackend {
  final Repository repository;
  final String? _token;
  final String _endpoint;
  final String? _identity;
  final int segmentIndex;
  final Set<CancelToken> _pending = {};
  bool _closed = false;
  late String _key;
  String? _fileId;
  WavClip? _uploadClip;
  int _chunkBytes = 1048576;
  // 在构造时冻结，不能延迟到用户第一次操作后才绑定身份。
  MeetingAudioRepository(this.repository,
      {String? uploadKey, this.segmentIndex = 0})
      : _token = repository.api.token,
        _identity = repository.api.recordingIdentity,
        _endpoint = repository.api.dio.options.baseUrl {
    if (segmentIndex < 0 || segmentIndex >= 24) {
      throw const AudioFailure('会议分段编号无效。');
    }
    if (uploadKey != null &&
        !RegExp(r'^[A-Za-z0-9_-]{1,100}$').hasMatch(uploadKey)) {
      throw const AudioFailure('上传恢复编号无效。');
    }
    _key = uploadKey ?? CommerceRepository.newKey();
  }
  @override
  bool get active =>
      !_closed &&
      _token != null &&
      _token.isNotEmpty &&
      repository.api.token == _token &&
      repository.api.recordingIdentity == _identity &&
      repository.api.dio.options.baseUrl == _endpoint;

  void _check() {
    if (!active) throw const AudioFailure('登录身份或服务地址已变化，请返回后重新进入。');
  }

  String _id(String id) {
    if (!RegExp(r'^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
        .hasMatch(id)) {
      throw const AudioFailure('音频来源编号无效，请刷新会议列表。');
    }
    return id;
  }

  Options _options(
          {ResponseType responseType = ResponseType.json,
          Map<String, dynamic>? headers}) =>
      Options(
          responseType: responseType,
          followRedirects: false,
          maxRedirects: 0,
          headers: {'Authorization': 'Bearer $_token', ...?headers});

  Future<T> _binary<T>(Future<T> Function(CancelToken) action) async {
    _check();
    final cancel = CancelToken();
    _pending.add(cancel);
    try {
      final result = await action(cancel);
      _check();
      return result;
    } on DioException catch (e) {
      // 旧请求的迟到 401 不得退出刚刚登录的新账号。
      if (e.response?.statusCode == 401 && active) {
        await repository.api.onUnauthorized?.call();
      }
      final status = e.response?.statusCode;
      if (active &&
          (const {408, 500, 502, 503, 504}.contains(status) ||
              const {
                DioExceptionType.connectionTimeout,
                DioExceptionType.sendTimeout,
                DioExceptionType.receiveTimeout,
                DioExceptionType.connectionError,
              }.contains(e.type))) {
        throw const RetryableAudioFailure();
      }
      throw AudioFailure(switch (e.response?.statusCode) {
        401 => '登录已失效，请重新登录后回听。',
        403 || 404 || 410 => '当前会议原音不可访问，请检查授权或来源是否已删除。',
        409 => '音频操作未完成，请检查文件容量及上传状态后重试。',
        _ => '音频请求未完成，请检查网络后手动重试。',
      });
    } on AudioFailure {
      rethrow;
    } catch (_) {
      // 流式响应建立后，传输中断未必包装为 DioException。统一收口并丢弃局部字节，
      // 不把底层地址、路径或解码异常带到界面，也不返回可播放的半份音频。
      throw const AudioFailure('音频读取未完成，请检查网络后手动重试。');
    } finally {
      _pending.remove(cancel);
      if (!cancel.isCancelled) cancel.cancel('audio operation finished');
    }
  }

  Future<Json> _json(String method, String path, {Json? body, String? key}) =>
      _binary((cancel) async {
        final response =
            await repository.api.dio.request<dynamic>('$_endpoint$path',
                data: body,
                options: _options(headers: {
                  if (key != null) 'Idempotency-Key': key,
                })
                  ..method = method,
                cancelToken: cancel);
        final envelope = response.data;
        if (envelope is! Map || envelope['data'] is! Map) {
          throw const AudioFailure('音频上传响应格式无效，请查询文件状态。');
        }
        return Map<String, dynamic>.from(envelope['data'] as Map);
      });

  @override
  Future<void> authorize(String taskId) => _binary((cancel) async {
        final response = await repository.api.dio.head<dynamic>(
            '$_endpoint/tasks/${_id(taskId)}/audio',
            queryParameters:
                segmentIndex == 0 ? null : {'segment_index': segmentIndex},
            options: _options(responseType: ResponseType.bytes),
            cancelToken: cancel);
        if (response.statusCode != 200 || response.isRedirect) {
          throw const AudioFailure('会议原音授权未确认。');
        }
      });

  @override
  Future<WavClip> download(String taskId) => _binary((cancel) async {
        final response = await repository.api.dio.get<ResponseBody>(
            '$_endpoint/tasks/${_id(taskId)}/audio',
            queryParameters:
                segmentIndex == 0 ? null : {'segment_index': segmentIndex},
            options: _options(responseType: ResponseType.stream),
            onReceiveProgress: (received, total) {
          if (received > WavClip.maxBytes || total > WavClip.maxBytes) {
            cancel.cancel('原音超过回听限制');
          }
        }, cancelToken: cancel);
        if (response.statusCode != 200 ||
            response.isRedirect ||
            response.data == null ||
            response.headers.value('content-type')?.split(';').first.trim() !=
                'audio/wav') {
          throw const AudioFailure('原音响应不符合要求，请重新选择会议。');
        }
        final declared =
            int.tryParse(response.headers.value('content-length') ?? '');
        if (declared != null &&
            (declared <= 0 || declared > WavClip.maxBytes)) {
          throw const AudioFailure('原音超过回听限制，请使用不超过 10 MiB 的 PCM WAV。');
        }
        final bytes = BytesBuilder(copy: false);
        await for (final block in response.data!.stream) {
          _check();
          if (bytes.length + block.length > WavClip.maxBytes) {
            throw const AudioFailure('原音超过回听限制，已停止下载。');
          }
          bytes.add(block);
        }
        if (declared != null && declared != bytes.length) {
          throw const AudioFailure('音频下载不完整，请检查网络后手动重试。');
        }
        return WavClip.checked(bytes.takeBytes());
      });

  @override
  Future<Json> upload(WavClip clip, void Function(double) progress) async {
    _check();
    if (_uploadClip != null && !identical(_uploadClip, clip)) {
      throw const AudioFailure('录音已改变，请放弃当前上传后重新开始。');
    }
    _uploadClip = clip;
    final name = '会议录音-$_key.wav';
    if (_fileId == null) {
      final allocated = await _json('POST', '/files/uploads',
          body: {
            'name': name,
            'purpose': 'audio',
            'size_bytes': clip.bytes.length,
          },
          key: _key);
      _check();
      final size = allocated['chunk_bytes'];
      if (size is! int ||
          size <= 0 ||
          size > 1048576 ||
          (allocated.containsKey('size_bytes') &&
              allocated['size_bytes'] != clip.bytes.length)) {
        throw const AudioFailure('上传分片配置无效，请联系管理员。');
      }
      _fileId = _id(allocated['id'] as String);
      _chunkBytes = size;
    }
    final id = _fileId!;
    final state = await _json('GET', '/files/$id/upload');
    _check();
    if (state['size_bytes'] != clip.bytes.length ||
        (state.containsKey('id') && state['id'] != id) ||
        (state.containsKey('chunk_bytes') &&
            state['chunk_bytes'] != _chunkBytes)) {
      throw const AudioFailure('上传文件状态不一致，请在文件管理中核对。');
    }
    if (state['state'] == 'ready' &&
        state.containsKey('received_bytes') &&
        state['received_bytes'] != clip.bytes.length) {
      throw const AudioFailure('服务器收件字节数不匹配，请在文件管理中核对。');
    }
    if (state['state'] != 'ready') {
      if (state['state'] != 'uploading') {
        throw const AudioFailure('上传已关闭，请在文件管理中核对。');
      }
      final indices = state['uploaded_chunks'];
      final count = (clip.bytes.length + _chunkBytes - 1) ~/ _chunkBytes;
      if (indices is! List ||
          indices.length > count ||
          indices.any((e) => e is! int || e < 0 || e >= count)) {
        throw const AudioFailure('上传进度状态无效，请重新查询。');
      }
      final uploaded = Set<int>.from(indices);
      final received = uploaded.fold<int>(
          0,
          (sum, i) =>
              sum +
              (clip.bytes.length - i * _chunkBytes).clamp(0, _chunkBytes));
      if (uploaded.length != indices.length ||
          (state.containsKey('received_bytes') &&
              state['received_bytes'] != received)) {
        throw const AudioFailure('分片进度与实际容量不一致，请重新查询。');
      }
      for (int offset = 0, index = 0;
          offset < clip.bytes.length;
          offset += _chunkBytes, index++) {
        _check();
        final end = (offset + _chunkBytes).clamp(0, clip.bytes.length);
        if (!uploaded.contains(index)) {
          final part = Uint8List.sublistView(clip.bytes, offset, end);
          await _binary((cancel) => repository.api.dio.put<dynamic>(
              '$_endpoint/files/$id/chunks/$index',
              data: Stream.value(part),
              options: _options(headers: {
                'Content-Type': 'application/octet-stream',
                'Content-Length': part.length
              }),
              cancelToken: cancel));
        }
        _check();
        progress(end / clip.bytes.length);
      }
      final ready = await _json('POST', '/files/$id/confirm',
          body: {}, key: 'confirm-$id');
      _check();
      if (ready['state'] != 'ready' ||
          (ready.containsKey('id') && ready['id'] != id) ||
          (ready.containsKey('size_bytes') &&
              ready['size_bytes'] != clip.bytes.length)) {
        throw const AudioFailure('上传确认未完成，请查询后重试。');
      }
    }
    progress(1);
    return {'kind': 'audio', 'id': id, 'version': 1, 'label': name};
  }

  @override
  void resetUpload() {
    _key = CommerceRepository.newKey();
    _fileId = null;
    _uploadClip = null;
    // 仅放弃本页意图，不自动删除服务端文件或现有数据。部分上传可在文件管理清理。
  }

  @override
  void close() {
    _closed = true;
    for (final cancel in _pending.toList()) {
      cancel.cancel('audio page closed');
    }
    _pending.clear();
    _uploadClip = null;
  }
}
