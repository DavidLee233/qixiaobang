"""维护七端公开日志；生成提交说明，不发布应用、不操作远端。"""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "infra/config/release-notes.json"
PLATFORMS = ("android", "ios", "web", "wechat", "windows", "macos", "linux")
LEVELS = ("系统级", "模块级", "功能级", "优化级")


def validate(data):
    """写入前检查基本结构；日期和版本是展示索引，不能重复。"""
    if set(data["platforms"]) != set(PLATFORMS):
        raise ValueError("必须包含七端")
    for versions in data["platforms"].values():
        seen = set()
        for version in versions:
            if version["version"] in seen:
                raise ValueError("版本重复")
            seen.add(version["version"])
            from datetime import date
            date.fromisoformat(version["date"])
            for entry in version["entries"]:
                date.fromisoformat(entry["date"])
                if entry["level"] not in LEVELS or not entry["title"].strip():
                    raise ValueError("级别或标题无效")
                for side in ("front", "back"):
                    if not isinstance(entry[side], list) or not all(
                        isinstance(line, str) and line.strip() for line in entry[side]
                    ):
                        raise ValueError("前后端说明必须为文本列表")
    return data


def read():
    return validate(json.loads(CATALOG.read_text(encoding="utf-8")))


def git_catalog(ref):
    """读取 Git 中的日志；首次提交允许文件尚不存在，错误引用则直接报错。"""
    subprocess.run(["git", "rev-parse", "--verify", ref], cwd=ROOT, check=True,
                   capture_output=True)
    result = subprocess.run(["git", "show", f"{ref}:infra/config/release-notes.json"],
                            cwd=ROOT, capture_output=True, encoding="utf-8")
    if result.returncode:
        return {"platforms": {p: [] for p in PLATFORMS}}
    return validate(json.loads(result.stdout))


def message(before, after):
    """按端和级别列出新增或改写的记录；删除也在提交说明中呈现。"""
    lines = ["更新七端版本日志"]
    for platform in PLATFORMS:
        old = {(v["version"], json.dumps(e, ensure_ascii=False, sort_keys=True))
               for v in before["platforms"][platform] for e in v["entries"]}
        new = {(v["version"], json.dumps(e, ensure_ascii=False, sort_keys=True))
               for v in after["platforms"][platform] for e in v["entries"]}
        if old == new:
            continue
        lines.extend(["", platform])
        for label, changes in (("新增或调整", new - old), ("移除或调整前", old - new)):
            for version, raw in sorted(changes):
                e = json.loads(raw)
                lines.append(f"  {label} v{version} {e['date']} {e['level']} {e['title']}")
                for side, name in (("front", "前端"), ("back", "后端")):
                    lines.extend(f"    {name}：{line}" for line in e[side])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    add = sub.add_parser("add")
    add.add_argument("--platform", choices=PLATFORMS, action="append", required=True)
    add.add_argument("--version", required=True)
    add.add_argument("--date", required=True)
    add.add_argument("--level", choices=LEVELS, required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--front", action="append", default=[])
    add.add_argument("--back", action="append", default=[])
    msg = sub.add_parser("message")
    msg.add_argument("--base", default="HEAD")
    msg.add_argument("--output", type=Path)
    sub.add_parser("commit")
    args = parser.parse_args()
    data = read()
    if args.command == "check":
        print("七端日志格式通过")
    elif args.command == "add":
        if not args.front and not args.back:
            parser.error("至少填写一条前端或后端说明")
        for platform in dict.fromkeys(args.platform):
            versions = data["platforms"][platform]
            version = next((v for v in versions if v["version"] == args.version), None)
            if version is None:
                version = {"version": args.version, "date": args.date,
                           "status": "更新记录", "entries": []}
                versions.append(version)
            version["entries"].append({"date": args.date, "level": args.level,
                                       "title": args.title, "front": args.front, "back": args.back})
        validate(data)
        temp = CATALOG.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(CATALOG)
    elif args.command == "commit":
        # 只使用已暂存的日志生成说明；不自动暂存其他文件，也不推送。
        staged = subprocess.run(["git", "show", ":infra/config/release-notes.json"],
                                cwd=ROOT, capture_output=True, encoding="utf-8")
        if staged.returncode:
            parser.error("请先暂存日志及本次源码")
        body = message(git_catalog("HEAD"), validate(json.loads(staged.stdout)))
        if body == "更新七端版本日志\n":
            parser.error("暂存日志没有条目变化，请先补充本次更新记录")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt",
                                         delete=False) as stream:
            stream.write(body)
            path = Path(stream.name)
        try:
            subprocess.run(["git", "commit", "-F", str(path)], cwd=ROOT, check=True)
        finally:
            path.unlink(missing_ok=True)
    else:
        body = message(git_catalog(args.base), data)
        if args.output:
            args.output.write_text(body, encoding="utf-8")
        else:
            print(body, end="")


if __name__ == "__main__":
    main()
