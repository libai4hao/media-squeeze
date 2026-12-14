# -*- coding: utf-8 -*-
"""对打好的 MediaSqueeze.exe 做冒烟：起窗自检 + 真压一段样片。

本机和 CI 共用同一条命令，避免「本地能跑、流水线不跑」两套口径：

    python scripts/smoke_exe.py
    python scripts/smoke_exe.py --exe dist\\MediaSqueeze.exe --sample bench\\samples\\sample_movie.mp4

两项都要求进程退出码为 0：exe 是 windowed 子系统，stdout 不一定接得到，
所以判定只认退出码和产物文件，不认打印内容。

退出码：0 = 全过，1 = 有失败。
"""
import argparse
import os
import subprocess
import sys
import tempfile

# 同 check_no_local_paths：runner 的 stdout 可能是 cp1252，中文输出会炸
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def run(cmd, timeout, label):
    print("→ {}".format(label))
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        print("  FAIL 超时（{}s）：{}".format(timeout, " ".join(cmd)))
        return None
    out = (p.stdout or "").strip()
    if out:
        print("  stdout: {}".format(out.replace("\n", " ")[:200]))
    if p.returncode != 0:
        err = (p.stderr or "").strip().replace("\n", " ")[:200]
        print("  FAIL 退出码 {} {}".format(p.returncode, err))
        return None
    print("  OK")
    return p


def main(argv):
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=os.path.join(here, "MediaSqueeze.exe"))
    ap.add_argument("--sample", default=os.path.join(here, "bench", "samples", "sample_movie.mp4"))
    ap.add_argument("--timeout", type=int, default=600, help="单项超时秒数")
    a = ap.parse_args(argv)

    fails = []
    if not os.path.isfile(a.exe):
        print("FAIL 找不到 exe：{}".format(a.exe))
        return 1
    print("exe: {} （{:.1f} MB）".format(a.exe, os.path.getsize(a.exe) / 1048576))

    if run([a.exe, "--selftest"], min(a.timeout, 180), "GUI 自检 --selftest") is None:
        fails.append("selftest")

    if not os.path.isfile(a.sample):
        print("SKIP CLI 冒烟：找不到样片 {}".format(a.sample))
    elif sys.platform != "win32":
        print("SKIP CLI 冒烟：非 Windows 不跑")
    else:
        out = os.path.join(tempfile.mkdtemp(prefix="ms_smoke_"), "smoke.mp4")
        p = run([a.exe, "--cli", a.sample, "-p", "compat", "-o", out, "--overwrite"],
                a.timeout, "CLI 冒烟（compat 预设）")
        if p is None:
            fails.append("cli")
        elif not (os.path.isfile(out) and os.path.getsize(out) > 0):
            print("  FAIL 没产出文件：{}".format(out))
            fails.append("cli-output")
        else:
            print("  产物 {:.0f} KB".format(os.path.getsize(out) / 1024))

    if fails:
        print("SMOKE FAILED：{}".format(", ".join(fails)))
        return 1
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))