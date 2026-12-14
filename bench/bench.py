# -*- coding: utf-8 -*-
"""用 ShanaEncoder 同款 ffmpeg 引擎跑压制矩阵，记录 体积/速度/VMAF/SSIM。"""
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 引擎与评测器一律从环境变量取，不写死本机路径：
#   SHANA_FFMPEG  ShanaEncoder 自带的 ffmpeg（ShanaEncoder.sha），GUI 同款引擎
#   FFMPEG_EVAL   带 libvmaf 的 ffmpeg.exe，用来算 VMAF / SSIM；不设则用 PATH 上的
SHANA_SHA = os.environ.get("SHANA_FFMPEG", "")


def engine():
    dst = os.path.join(tempfile.gettempdir(), "ShanaEncoder_ffmpeg.exe")
    if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(SHANA_SHA):
        shutil.copy2(SHANA_SHA, dst)
    return dst


EVAL = os.environ.get("FFMPEG_EVAL", "") or (shutil.which("ffmpeg") or "")
PROBE = (shutil.which("ffprobe") or
         os.path.join(os.path.dirname(EVAL), "ffprobe.exe") if EVAL else "ffprobe")
CLIPS = os.path.join(ROOT, "bench", "clips")
OUT = os.path.join(ROOT, "bench", "out")
MET = os.path.join(ROOT, "bench", "metrics")

BELOW_NORMAL = 0x00004000

# 长任务防护：这台机器满核跑 x265 有掉电风险，允许用环境变量压住负载
#   BENCH_THREADS  每个编码任务的线程/线程池数，0 = 不限（默认）
#   BENCH_PAUSE    每个样本之间的空档秒数，默认 0
THREADS = int(os.environ.get("BENCH_THREADS", "0") or 0)
PAUSE = float(os.environ.get("BENCH_PAUSE", "0") or 0)


def limit_threads(vargs, n):
    """x265 用 pools 限线程池，x264/AMF 用 -threads；n=0 表示不动。"""
    if not n:
        return list(vargs)
    if "libx265" in vargs:
        return list(vargs) + ["-x265-params", f"pools={n}"]
    return list(vargs) + ["-threads", str(n)]

AUDIO = ["-c:a", "aac", "-b:a", "128k"]   # 用内置 aac：libfdk_aac 属 non-free，多数发行版 ffmpeg 没有
BASE = ["-map", "0:v:0", "-map", "0:a:0?", "-sn", "-movflags", "+faststart"]

CASES = {
    "movie": [
        ("x265_crf20_medium", ["-c:v", "libx265", "-crf", "20", "-preset", "medium"]),
        ("x265_crf23_medium", ["-c:v", "libx265", "-crf", "23", "-preset", "medium"]),
        ("x265_crf26_medium", ["-c:v", "libx265", "-crf", "26", "-preset", "medium"]),
        ("x264_crf23_medium", ["-c:v", "libx264", "-crf", "23", "-preset", "medium"]),
        ("amf_hevc_qp26_speed", ["-c:v", "hevc_amf", "-rc", "cqp", "-qp_i", "26", "-qp_p", "26",
                                  "-quality", "speed", "-profile:v", "main"]),
        ("amf_hevc_qp24_balanced", ["-c:v", "hevc_amf", "-rc", "cqp", "-qp_i", "24", "-qp_p", "24",
                                     "-quality", "balanced", "-profile:v", "main"]),
    ],
    "anim": [
        ("x265_crf20_anim", ["-c:v", "libx265", "-crf", "20", "-preset", "medium", "-tune", "animation"]),
        ("x265_crf23_anim", ["-c:v", "libx265", "-crf", "23", "-preset", "medium", "-tune", "animation"]),
        ("x265_crf26_anim", ["-c:v", "libx265", "-crf", "26", "-preset", "medium", "-tune", "animation"]),
        ("x265_crf23_plain", ["-c:v", "libx265", "-crf", "23", "-preset", "medium"]),
        ("x264_crf23_medium", ["-c:v", "libx264", "-crf", "23", "-preset", "medium"]),
        ("amf_hevc_qp26_speed", ["-c:v", "hevc_amf", "-rc", "cqp", "-qp_i", "26", "-qp_p", "26",
                                  "-quality", "speed", "-profile:v", "main"]),
    ],
}

# 真实素材（10 秒 1080p，体积大、不入库）优先；缺了就退回仓库自带的合成小样片
SOURCES = {
    "movie": os.path.join(CLIPS, "movie_jellyfish_1080p.mp4"),
    "anim": os.path.join(CLIPS, "anim_sintel_1080p.mp4"),
}
SAMPLES = {
    "movie": os.path.join(ROOT, "bench", "samples", "sample_movie.mp4"),
    "anim": os.path.join(ROOT, "bench", "samples", "sample_anim.mp4"),
}


def source_for(kind):
    """返回 (路径, 是否合成样片)。合成样片只能验证流程，画质结论不能拿它说话。"""
    real = SOURCES.get(kind)
    if real and os.path.isfile(real):
        return real, False
    sample = SAMPLES.get(kind)
    return (sample, True) if sample and os.path.isfile(sample) else (None, False)


def run(cmd, timeout=1800):
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout,
                       creationflags=BELOW_NORMAL)
    return p, time.time() - t0


def probe(path):
    p = subprocess.run([PROBE, "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height,r_frame_rate,nb_frames",
                        "-show_entries", "format=duration,size,bit_rate",
                        "-of", "json", path], capture_output=True, text=True)
    d = json.loads(p.stdout)
    st = d["streams"][0]
    fm = d["format"]
    return {
        "width": st["width"], "height": st["height"],
        "fps": st["r_frame_rate"],
        "frames": int(st.get("nb_frames") or 0),
        "duration": float(fm["duration"]),
        "size": int(fm["size"]),
        "bitrate": int(fm.get("bit_rate") or 0),
    }


def vmaf(dist, ref):
    cmd = [EVAL, "-hide_banner", "-y", "-i", dist, "-i", ref, "-lavfi",
           "[0:v]setpts=PTS-STARTPTS[d];[1:v]setpts=PTS-STARTPTS[r];[d][r]libvmaf=n_threads=8",
           "-an", "-f", "null", "-"]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"VMAF score:\s*([\d.]+)", p.stderr)
    return float(m.group(1)) if m else None


def ssim(dist, ref):
    cmd = [EVAL, "-hide_banner", "-y", "-i", dist, "-i", ref, "-lavfi",
           "[0:v][1:v]ssim", "-an", "-f", "null", "-"]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"All:([\d.]+)", p.stderr)
    return float(m.group(1)) if m else None


def main():
    global SHANA_SHA
    if not SHANA_SHA or not os.path.isfile(SHANA_SHA or ""):
        # 没有 ShanaEncoder 也能跑通流程：退回评测器/ PATH 上的同一个 ffmpeg
        fallback = EVAL if EVAL and os.path.isfile(EVAL) else ""
        if not fallback:
            print("缺少基准引擎：请设置 SHANA_FFMPEG 指向 ShanaEncoder 自带的 ffmpeg（ShanaEncoder.sha）")
            return 2
        SHANA_SHA = fallback
        print(f"未设置 SHANA_FFMPEG，改用 {os.path.basename(fallback)} 作为引擎（只验流程，不与测试报告的 ShanaEncoder 数据横比）")
    if not EVAL or not os.path.isfile(EVAL):
        print("缺少评测器：请设置 FFMPEG_EVAL 指向带 libvmaf 的 ffmpeg.exe")
        return 2
    resolved = {k: source_for(k) for k in CASES}
    missing = [k for k, (p, _) in resolved.items() if not p]
    if missing:
        print("缺少样片（10 秒 / 1080p，测试口径见 docs\\测试报告.md），先放到：")
        for k in missing:
            print("  " + SOURCES[k])
        print("或运行 bench\\make_samples.ps1 生成可再分发的合成样片")
        return 2
    if any(synthetic for _, synthetic in resolved.values()):
        print("注意：在用 bench\\samples 的合成样片，VMAF / 体积只用于回归对比，不能当真实素材的画质结论")
    enc = engine()
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(MET, exist_ok=True)
    rows = []
    for kind, cases in CASES.items():
        src = resolved[kind][0]
        info = probe(src)
        print(f"\n=== {kind}: {os.path.basename(src)} {info['width']}x{info['height']} "
              f"{info['bitrate']/1e6:.1f} Mbps ===", flush=True)
        for name, vargs in cases:
            dst = os.path.join(OUT, f"{kind}_{name}.mp4")
            cmd = [enc, "-hide_banner", "-y", "-i", src] + BASE + limit_threads(vargs, THREADS) + AUDIO + [dst]
            p, dt = run(cmd)
            if PAUSE:
                time.sleep(PAUSE)
            if p.returncode != 0 or not os.path.exists(dst):
                print(f"  [FAIL] {name}: {p.stderr[-400:]}", flush=True)
                continue
            o = probe(dst)
            v = vmaf(dst, src)
            s = ssim(dst, src)
            row = {
                "kind": kind, "case": name,
                "src_mbps": round(info["bitrate"] / 1e6, 2),
                "out_mbps": round(o["bitrate"] / 1e6, 2),
                "size_mb": round(o["size"] / 1048576, 2),
                "ratio_pct": round(o["size"] / info["size"] * 100, 1),
                "encode_s": round(dt, 1),
                "enc_fps": round(info["frames"] / dt, 1) if info["frames"] else None,
                "vmaf": v, "ssim": s,
            }
            rows.append(row)
            print(f"  {name:24s} {row['out_mbps']:6.2f} Mbps  {row['size_mb']:6.2f} MB  "
                  f"{row['ratio_pct']:5.1f}%  {row['encode_s']:6.1f}s  "
                  f"VMAF {v if v else '-'}  SSIM {s}", flush=True)
    if not rows:
        print("没有成功样本，未写 CSV")
        return 1
    # 合成样片不覆盖真实素材的基准数据，免得把测试报告的口径冲掉
    csv_name = "results_samples.csv" if any(s for _, s in resolved.values()) else "results.csv"
    with open(os.path.join(MET, csv_name), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print("\nsaved:", os.path.join(MET, csv_name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
