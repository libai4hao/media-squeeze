# -*- coding: utf-8 -*-
"""压力片段上的画质代价：暗场色带、胶片颗粒、快速横摇。

bench.py 的矩阵跑的是"通用画面"，看不出这三类极端的代价。这里用仓库自带的
合成压力片段，比 CRF 20 / 23 / 26 的体积与 VMAF，回答"哪类内容最吃码率、
画质最低掉到多少"。数字只用来横向对比同类片段，不代表真实影片成绩。

跑法（仓库根目录）：
    $env:FFMPEG_EVAL = '...\\ffmpeg.exe'      # 带 libvmaf
    python bench\\stress.py
"""
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bench as B  # noqa: E402  复用引擎/探测/VMAF 同一套口径

CLIPS = [
    ("darkgrad", "暗场渐变", os.path.join(B.ROOT, "bench", "samples", "sample_darkgrad.mp4")),
    ("grain", "胶片颗粒", os.path.join(B.ROOT, "bench", "samples", "sample_grain.mp4")),
    ("pan", "快速横摇", os.path.join(B.ROOT, "bench", "samples", "sample_pan.mp4")),
]

CASES = [
    ("x265_crf20", ["-c:v", "libx265", "-crf", "20", "-preset", "medium"]),
    ("x265_crf23", ["-c:v", "libx265", "-crf", "23", "-preset", "medium"]),
    ("x265_crf26", ["-c:v", "libx265", "-crf", "26", "-preset", "medium"]),
]


def main():
    if not B.EVAL or not os.path.isfile(B.EVAL):
        print("缺少评测器：请设置 FFMPEG_EVAL 指向带 libvmaf 的 ffmpeg.exe")
        return 2
    enc = B.SHANA_SHA if (B.SHANA_SHA and os.path.isfile(B.SHANA_SHA)) else B.EVAL
    if not enc or not os.path.isfile(enc):
        print("缺少基准引擎：设置 SHANA_FFMPEG，或用 PATH 上的 ffmpeg")
        return 2
    missing = [p for _, _, p in CLIPS if not os.path.isfile(p)]
    if missing:
        print("缺少压力样片，先跑 bench\\make_samples.ps1 生成：")
        for p in missing:
            print("  " + p)
        return 2

    os.makedirs(B.OUT, exist_ok=True)
    os.makedirs(B.MET, exist_ok=True)
    rows = []
    for key, label, src in CLIPS:
        info = B.probe(src)
        print(f"\n=== {label}（{os.path.basename(src)} {info['width']}x{info['height']} "
              f"{info['bitrate']/1e6:.2f} Mbps）===", flush=True)
        for name, vargs in CASES:
            dst = os.path.join(B.OUT, f"stress_{key}_{name}.mp4")
            cmd = ([enc, "-hide_banner", "-y", "-i", src] + B.BASE
                   + B.limit_threads(vargs, B.THREADS) + B.AUDIO + [dst])
            p, dt = B.run(cmd)
            if p.returncode != 0 or not os.path.exists(dst):
                print(f"  [FAIL] {name}: {p.stderr[-300:]}", flush=True)
                continue
            o = B.probe(dst)
            v = B.vmaf(dst, src)
            s = B.ssim(dst, src)
            row = {"clip": key, "label": label, "case": name,
                   "src_mbps": round(info["bitrate"] / 1e6, 2),
                   "out_mbps": round(o["bitrate"] / 1e6, 2),
                   "size_kb": round(o["size"] / 1024, 1),
                   "ratio_pct": round(o["size"] / info["size"] * 100, 1),
                   "encode_s": round(dt, 1), "vmaf": v, "ssim": s}
            rows.append(row)
            print(f"  {name:12s} {row['out_mbps']:6.2f} Mbps  {row['size_kb']:7.1f} KB  "
                  f"{row['ratio_pct']:5.1f}%  VMAF {v if v else '-'}  SSIM {s}", flush=True)
            if B.PAUSE:
                import time
                time.sleep(B.PAUSE)
    if not rows:
        print("没有成功样本，未写 CSV")
        return 1
    path = os.path.join(B.MET, "results_stress.csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("\nsaved:", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())