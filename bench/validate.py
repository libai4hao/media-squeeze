# -*- coding: utf-8 -*-
"""验证交付工具的 CLI 路径：与 Shana 引擎基准对照 VMAF。

环境变量：
  PYTHON       用来跑 app.py 的解释器，默认当前解释器
  FFMPEG_EVAL  带 libvmaf 的 ffmpeg.exe，默认 PATH 上的 ffmpeg
"""
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.environ.get("PYTHON", "") or sys.executable
APP = os.path.join(ROOT, "app", "app.py")
EVAL = os.environ.get("FFMPEG_EVAL", "") or (shutil.which("ffmpeg") or "")
OUT = os.path.join(ROOT, "bench", "out")

MOVIE = os.path.join(ROOT, "bench", "clips", "movie_jellyfish_1080p.mp4")
ANIM = os.path.join(ROOT, "bench", "clips", "anim_sintel_1080p.mp4")
SAMPLES = {
    "movie": os.path.join(ROOT, "bench", "samples", "sample_movie.mp4"),
    "anim": os.path.join(ROOT, "bench", "samples", "sample_anim.mp4"),
}


def pick(real, kind):
    """真实素材优先，缺了退回仓库自带的合成样片（只验流程，不代表真实画质）"""
    if os.path.isfile(real):
        return real
    sample = SAMPLES[kind]
    return sample if os.path.isfile(sample) else None


def vmaf(dist, ref):
    p = subprocess.run([EVAL, "-hide_banner", "-y", "-i", dist, "-i", ref, "-lavfi",
                        "[0:v]setpts=PTS-STARTPTS[d];[1:v]setpts=PTS-STARTPTS[r];[d][r]libvmaf=n_threads=8",
                        "-an", "-f", "null", "-"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    m = re.search(r"VMAF score:\s*([\d.]+)", p.stderr)
    return float(m.group(1)) if m else None


def run(clip, preset, q, tag):
    out = os.path.join(OUT, f"tool_{tag}.mp4")
    p = subprocess.run([PY, APP, "--cli", clip, "-p", preset, "-q", str(q), "-o", out],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        res = json.loads(p.stdout)
    except Exception:
        print("FAIL", tag, p.stdout[-300:], p.stderr[-300:])
        return None
    v = vmaf(res["output"], clip) if res["ok"] else None
    print(f"{tag:22s} {res['out_bytes']/1048576:6.2f} MB  {res['seconds']:5.1f}s  "
          f"{res['out_bytes']/res['src_bytes']*100:5.1f}%  VMAF {v}", flush=True)
    return v


def main():
    if not EVAL or not os.path.isfile(EVAL):
        print("缺少评测器：请设置 FFMPEG_EVAL 指向带 libvmaf 的 ffmpeg.exe")
        return 2
    movie = pick(MOVIE, "movie")
    anim = pick(ANIM, "anim")
    missing = [p for p in (movie, anim) if not p]
    if missing:
        print("缺少样片（10 秒 / 1080p，测试口径见 docs\\测试报告.md），先放到：")
        for p in (MOVIE, ANIM):
            print("  " + p)
        print("或运行 bench\\make_samples.ps1 生成可再分发的合成样片")
        return 2
    if movie != MOVIE or anim != ANIM:
        print("注意：在用 bench\\samples 的合成样片，VMAF 只用于回归对比")
    os.makedirs(OUT, exist_ok=True)
    print("== 工具 CLI vs 基准 ==")
    run(movie, "movie", 58, "movie_crf23")
    run(movie, "movie", 75, "movie_crf21")
    run(anim, "anim", 58, "anim_crf23")
    run(anim, "anim", 75, "anim_crf21")
    run(movie, "fast", 50, "movie_amf_qp26")
    run(anim, "fast", 50, "anim_amf_qp26")
    return 0


if __name__ == "__main__":
    sys.exit(main())