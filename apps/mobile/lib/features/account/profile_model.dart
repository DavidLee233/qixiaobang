import 'package:characters/characters.dart';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import '../../core/api.dart';
import '../commerce/commerce_repository.dart';

/// 资料编辑的事务边界是服务端PUT。文件确认成功不表示资料保存成功。
/// 保留上传ID与幂等键，保存失败重试不重新预留空间；取消仅清理本次新文件。
class ProfileModel extends ChangeNotifier {
  final CommerceRepository repository;
  ProfileModel(this.repository) : _session = UploadSession(repository.api);
  final UploadSession _session;

  void _check() {
    if (closed) throw ApiFailure('资料页已关闭');
    try {
      _session.check();
    } on ApiFailure {
      nickname = '';
      gender = 'unknown';
      version = 0;
      avatar = selection = null;
      avatarId = pendingId = fileName = null;
      rethrow;
    }
  }

  String nickname = '', gender = 'unknown';
  String? avatarId, pendingId, fileName;
  int version = 0, chunkBytes = 1048576;
  Uint8List? avatar, selection;
  bool loading = true, busy = false, closed = false;
  Object? error;
  double progress = 0;
  final String uploadKey = CommerceRepository.newKey();
  void signal() {
    if (!closed) notifyListeners();
  }

  Future<void> load() async {
    loading = true;
    error = null;
    // 刷新可能返回已删除的头像或失效授权，不能继续沿用上次的私有快照。
    avatar = null;
    avatarId = null;
    nickname = '';
    gender = 'unknown';
    version = 0;
    signal();
    try {
      _check();
      final profile = await repository.get('/profile');
      _check();
      // Repository.normalize展开记录data，保留id/version，禁止直接把外层data当昵称。
      nickname = profile['nickname']?.toString() ?? '';
      gender = profile['gender']?.toString() ?? 'unknown';
      version = profile['version'] as int;
      avatarId = profile['avatar_file_id'] as String?;
      if (avatarId != null) {
        final response = await repository.api.dio.get<List<int>>(
            '/files/$avatarId/download',
            options: Options(
                responseType: ResponseType.bytes,
                headers: {'Authorization': 'Bearer ${repository.api.token}'}));
        _check();
        avatar = Uint8List.fromList(response.data!);
      }
    } catch (e) {
      error = e;
    } finally {
      loading = false;
      signal();
    }
  }

  void choose(Uint8List bytes, String name) {
    _check();
    if (bytes.isEmpty || bytes.length > 5 * 1024 * 1024) {
      throw ApiFailure('请选择不超过5 MiB的图片');
    }
    if (pendingId != null) throw ApiFailure('请先保存或取消当前上传后再更换图片');
    selection = bytes;
    fileName = name;
    progress = 0;
    error = null;
    signal();
  }

  Future<bool> save(String name, String selectedGender) async {
    if (busy) return false;
    if (name.trim().isEmpty || name.trim().characters.length > 20) {
      error = ApiFailure('昵称须为1至20个可见字符');
      signal();
      return false;
    }
    if (!['male', 'female', 'unknown'].contains(selectedGender)) {
      error = ApiFailure('请选择性别');
      signal();
      return false;
    }
    busy = true;
    error = null;
    signal();
    try {
      _check();
      if (selection != null) {
        if (pendingId == null) {
          final created = await repository.command(
              '/files/uploads',
              {
                'name': fileName,
                'purpose': 'avatar',
                'size_bytes': selection!.length
              },
              uploadKey);
          _check();
          pendingId = created['id'] as String;
          chunkBytes = created['chunk_bytes'] as int;
        }
        await repository.uploadChunks(pendingId!, selection!, chunkBytes,
            (value) {
          progress = value;
          signal();
        });
      }
      _check();
      try {
        await repository.write('PUT', '/profile', {
          'version': version,
          'nickname': name.trim(),
          'gender': selectedGender,
          'avatar_file_id': pendingId ?? avatarId
        });
      } on ApiFailure catch (failure) {
        _check();
        // 只有资料版本冲突才提示重读，上传失败另行处理；严禁自动覆盖另一端的修改。
        if (failure.status != 409 || failure.code != 'version_conflict') {
          rethrow;
        }
        throw ApiFailure('资料已在其他页面或设备更新，本次未保存。请先复制要保留的修改，再点“重新读取资料”核对。',
            status: failure.status,
            code: failure.code,
            requestId: failure.requestId);
      }
      _check();
      // 到此服务端资料已持久化；所选文件才正式成为当前头像。
      avatarId = pendingId ?? avatarId;
      avatar = selection ?? avatar;
      pendingId = null;
      selection = null;
      nickname = name.trim();
      gender = selectedGender;
      return true;
    } catch (e) {
      error = e;
      return false;
    } finally {
      busy = false;
      signal();
    }
  }

  Future<bool> cancel() async {
    if (busy) return false;
    busy = true;
    error = null;
    signal();
    try {
      _check();
      if (pendingId == null) {
        selection = null;
        return true;
      }
      await repository.write('DELETE', '/files/$pendingId', {},
          key: 'cancel-avatar-$pendingId');
      _check();
      pendingId = null;
      selection = null;
      return true;
    } catch (e) {
      error = ApiFailure('新头像清理未确认，请重试或到文件管理清理：$e');
      return false;
    } finally {
      busy = false;
      signal();
    }
  }

  @override
  void dispose() {
    closed = true;
    avatar = null;
    selection = null;
    super.dispose();
  }
}
