# -*- coding: utf-8 -*-
"""扫本机绝对路径泄漏。

公开仓库不能出现开发机的盘符路径、家目录、安装路径。这个脚本给 CI 和本地共用：
源码按行扫（给行号），打包产物按字节扫（exe 里的字符串可能是 UTF-8 也可能是 UTF-16LE）。

判定口径刻意收窄，只认「带完整路径结构」的绝对路径。像 `ShanaEncoder`
这种软件名、`...\\tools\\` 这种省略写法不算泄漏——它们在文档里是必要的说明。

用法：
    python scripts/check_no_local_paths.py                 # 扫仓库
    python scripts/check_no_local_paths.py MediaSqueeze.exe  # 扫产物
    python scripts/check_no_local_paths.py --quiet .       # 只靠退出码

退出码：0 = 干净，1 = 有命中（按 GitHub Actions 的 ::error 格式指出位置）。
"""
import os
import re
import sys

# Windows runner 的 stdout 默认是 cp1252，直接 print 中文会 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# 关键词拆开拼，避免本文件自身被扫中；只用于二进制产物，扫源码时不启用
BINARY_WORDS = ["Ana" + "conda", "Shana" + "Encoder", "utools", "vibe" + "-work"]

# 盘符路径：必须至少两段（D:\x 算，e:\s 这种正则片段不算），且不能是 https:// 的 s://
DRIVE = r"(?<![A-Za-z0-9+.\-])[A-Za-z]:[\\/](?:[^\\/:*?\"<>|\s]+[\\/])+[^\\/:*?\"<>|\s]*"
TEXT_PATTERNS = [
    (re.compile(DRIVE), "本机盘符路径"),
    (re.compile(r"(?<![\w/])/home/[A-Za-z0-9_.\-]+/"), "Unix 家目录"),
    (re.compile(r"(?<![\w/])/Users/[A-Za-z0-9_.\-]+/"), "macOS 家目录"),
]

BINARY_PATTERNS = [
    # 段内只允许 ASCII 路径字符：exe 里随机字节凑出 "a:\..." 的情况必须排除掉
    (re.compile(rb"(?<![A-Za-z0-9])[A-Za-z]:(?:\\[A-Za-z0-9_.\- ]+){2,}"), "本机盘符路径"),
    (re.compile(rb"/home/[A-Za-z0-9_.\-]+/"), "Unix 家目录"),
    (re.compile(rb"/Users/[A-Za-z0-9_.\-]+/"), "macOS 家目录"),
]
for _w in BINARY_WORDS:
    BINARY_PATTERNS.append((re.compile(_w.encode(), re.I), "本机安装/工作目录"))

SKIP_DIRS = {".git", ".venv", "build", "dist", "__pycache__", ".idea", ".mypy_cache"}
# 只扫打包产物，媒体/图片里的编码器元数据不算泄漏
BINARY_EXT = {".exe", ".dll", ".pyd", ".pyz", ".whl", ".so", ".dylib"}
# 媒体按字节扫会命中随机字节，直接跳过（它们也不可能带出开发机路径）
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp",
            ".mp4", ".mov", ".mkv", ".webm", ".avi",
            ".m4a", ".mp3", ".opus", ".wav", ".flac",
            ".zip", ".7z", ".gz", ".ttf", ".woff", ".woff2", ".pdf"}
SELF = os.path.basename(__file__)


def walk(targets):
    for t in targets:
        if os.path.isfile(t):
            yield t
            continue
        for root, dirs, files in os.walk(t):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for f in sorted(files):
                yield os.path.join(root, f)


def printable(frag):
    return "".join(c if c.isprintable() else "." for c in frag.decode("utf-8", "replace"))


def nul_ratio(blob):
    return blob.count(0) / float(len(blob)) if blob else 0.0


def scan_binary(path):
    """exe 里的字符串可能是 UTF-8，也可能是 UTF-16（Windows 资源段）。
    宽字符的特征是「一半字节是 0」，所以看另一种奇偶位的零占比来判断，
    而不是要求整份文件都是 0——真实的 exe 两种混着放。"""
    with open(path, "rb") as fh:
        data = fh.read()
    views = [("u8", data)]
    if b"\x00" in data and len(data) > 64:
        odd, even = data[1::2], data[0::2]
        if nul_ratio(odd) > 0.5:
            views.append(("u16le", even))
        if nul_ratio(even) > 0.5:
            views.append(("u16be", odd))
    hits = []
    for label, blob in views:
        for pat, why in BINARY_PATTERNS:
            m = pat.search(blob)
            if m:
                frag = blob[max(0, m.start() - 24):m.start() + 56]
                hits.append("{}（{}）…{}…".format(why, label, printable(frag)))
    return hits


def scan_text(path):
    hits = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for no, line in enumerate(fh, 1):
                for pat, why in TEXT_PATTERNS:
                    m = pat.search(line)
                    if m:
                        hits.append((no, "{}：{}".format(why, m.group(0))))
    except OSError as exc:
        hits.append((0, "读取失败：{}".format(exc)))
    return hits


def main(argv):
    quiet = "--quiet" in argv
    targets = [a for a in argv if not a.startswith("--")] or ["."]
    bad = 0
    checked = 0
    for path in walk(targets):
        try:
            rel = os.path.relpath(path) if os.path.isabs(path) else path
        except ValueError:            # 跨盘符时 relpath 会抛，退回绝对路径
            rel = path
        if os.path.basename(path) == SELF:
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext in SKIP_EXT:
            continue
        checked += 1
        if ext in BINARY_EXT:
            for h in scan_binary(path):
                bad += 1
                print("::error file={}::{}".format(rel, h))
        else:
            for no, h in scan_text(path):
                bad += 1
                print("::error file={},line={}::{}".format(rel, no, h))
    if not quiet:
        print("已扫描 {} 个文件，命中 {} 处本机路径".format(checked, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))