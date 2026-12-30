// ignore: deprecated_member_use
import 'package:flutter/material.dart';
import 'package:file_picker/file_picker.dart';
import '../../core/widgets.dart';
import '../commerce/commerce_repository.dart';
import 'profile_model.dart';

class ProfilePage extends StatefulWidget {
  final CommerceRepository repository;
  const ProfilePage({super.key, required this.repository});
  @override
  State<ProfilePage> createState() => _ProfileState();
}

class _ProfileState extends State<ProfilePage> {
  late final model = ProfileModel(widget.repository);
  final nickname = TextEditingController();
  String gender = 'unknown';
  bool allowPop = false;
  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    await model.load();
    if (mounted) {
      nickname.text = model.nickname;
      setState(() => gender = model.gender);
    }
  }

  Future<void> cancel() async {
    if (await model.cancel() && mounted) {
      setState(() => allowPop = true);
      Navigator.pop(context, false);
    }
  }

  @override
  void dispose() {
    model.dispose();
    nickname.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext outerContext) => ListenableBuilder(
      listenable: model,
      builder: (c, _) => PopScope(
          canPop: allowPop || (!model.busy && model.pendingId == null),
          onPopInvokedWithResult: (popped, result) {
            if (!popped && !model.busy) cancel();
          },
          child: Scaffold(
              appBar: AppBar(
                  title: const Text('编辑个人资料'),
                  leading: IconButton(
                      tooltip: '取消',
                      onPressed: model.busy ? null : cancel,
                      icon: const Icon(Icons.close))),
              body: model.loading
                  ? const Center(child: CircularProgressIndicator())
                  : ListView(padding: const EdgeInsets.all(24), children: [
                      Center(
                          child: CircleAvatar(
                              radius: 48,
                              backgroundImage:
                                  (model.selection ?? model.avatar) == null
                                      ? null
                                      : MemoryImage(
                                          (model.selection ?? model.avatar)!),
                              child: (model.selection ?? model.avatar) == null
                                  ? const Icon(Icons.person_outline, size: 48)
                                  : null)),
                      TextButton.icon(
                          onPressed: model.busy
                              ? null
                              : () async {
                                  try {
                                    final result = await FilePicker.platform
                                        .pickFiles(
                                            type: FileType.image,
                                            withData: true);
                                    if (result == null || !mounted) return;
                                    final file = result.files.single;
                                    if (file.bytes == null) {
                                      inform(context, '无法读取图片，请重新选择');
                                      return;
                                    }
                                    model.choose(file.bytes!, file.name);
                                  } catch (e) {
                                    if (mounted) inform(context, '选择图片失败：$e');
                                  }
                                },
                          icon: const Icon(Icons.photo_library_outlined),
                          label: const Text('从相册选择头像')),
                      const Text('图片不超过5 MiB。仅在点击保存时上传；取消不修改个人资料。',
                          textAlign: TextAlign.center),
                      const SizedBox(height: 24),
                      TextField(
                          controller: nickname,
                          enabled: !model.busy,
                          decoration: const InputDecoration(
                              labelText: '昵称', helperText: '最多20个可见字符')),
                      const SizedBox(height: 20),
                      DropdownButtonFormField<String>(
                          initialValue: gender,
                          decoration: const InputDecoration(labelText: '性别'),
                          items: const [
                            DropdownMenuItem(
                                value: 'unknown', child: Text('未知')),
                            DropdownMenuItem(value: 'male', child: Text('男')),
                            DropdownMenuItem(value: 'female', child: Text('女'))
                          ],
                          onChanged: model.busy
                              ? null
                              : (v) => setState(() => gender = v!)),
                      const SizedBox(height: 24),
                      if (model.busy) ...[
                        LinearProgressIndicator(value: model.progress),
                        Text('提交中 ${(model.progress * 100).round()}%')
                      ],
                      if (model.error != null) ...[
                        Text('${model.error}',
                            style: TextStyle(
                                color: Theme.of(c).colorScheme.error)),
                        TextButton(
                            onPressed: model.busy ? null : load,
                            child: const Text('重新读取资料'))
                      ],
                      FilledButton(
                          onPressed: model.busy
                              ? null
                              : () async {
                                  if (await model.save(nickname.text, gender) &&
                                      mounted) {
                                    setState(() => allowPop = true);
                                    Navigator.pop(context, true);
                                  }
                                },
                          child: const Text('保存资料')),
                      TextButton(
                          onPressed: model.busy ? null : cancel,
                          child: const Text('取消')),
                    ]))));
}
