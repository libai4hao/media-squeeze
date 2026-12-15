# -*- coding: utf-8 -*-
"""
轻压 MediaSqueeze —— 简洁的音视频 / 图片压制工具
纯 ffmpeg 封装：拖放文件，选预设，一键压缩。支持队列、进度、体积对比、低负载保护。
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except Exception:
    HAS_DND = False

APP_NAME = "轻压 MediaSqueeze"
VERSION = "1.3.1"

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".ts", ".m2ts", ".wmv", ".flv",
             ".webm", ".m4v", ".mpg", ".mpeg", ".mts", ".rmvb"}
AUDIO_EXT = {".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".opus", ".wma", ".ape"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".jxl", ".avif"}
# 10-bit 源：x265 能原样吃下，不能按 8-bit 强转（否则暗部与渐变会塌）
TEN_BIT_PIXFMTS = {"yuv420p10le", "yuv422p10le", "yuv444p10le", "p010le", "p016le"}
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}   # PQ / HLG

# ---------------------------------------------------------------- paths
def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_tool(name):
    """查找外部工具：程序目录 tools/ → 程序目录 → 环境变量 <NAME>_PATH → PATH。

    不写死本机路径，换机器后把 ffmpeg 放 tools\\ 或设置 FFMPEG_PATH 即可。
    """
    exe = name + (".exe" if os.name == "nt" else "")
    env = os.environ.get(name.upper() + "_PATH", "")
    cands = [os.path.join(app_dir(), "tools", exe),
             os.path.join(app_dir(), exe),
             env.strip(),
             shutil.which(name) or ""]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")

# 缺引擎时给的落地点。只放官网/构建页，不放任何镜像直链（版本会过期，链接一死更难查）
FFMPEG_DOWNLOAD_URL = "https://www.gyan.dev/ffmpeg/builds/#release-builds"


def ffmpeg_missing_text():
    """缺 ffmpeg 时给用户看的说明：三种放法 + 该下哪个包。"""
    return (
        "缺少 ffmpeg / ffprobe。\n\n"
        "本程序只是 ffmpeg 的外壳，引擎要自己准备。三种放法任选一种：\n"
        "1. 把 ffmpeg.exe 与 ffprobe.exe 放进程序目录的 tools\\ 下（推荐，换机器跟着走）\n"
        "2. 放程序目录下（与 exe 同级）\n"
        "3. 设置环境变量 FFMPEG_PATH / FFPROBE_PATH 指向完整路径，或把 ffmpeg 的 bin 加进 PATH\n\n"
        "下载：打开下面的页面，取「ffmpeg-release-full」那个包（full 版才带 libx265 / "
        "libx264 / libopus / libmp3lame，essentials 版会缺编码器），解压后把 bin\\ 里的两个 exe 拿走。\n"
        + FFMPEG_DOWNLOAD_URL
    )


def prompt_missing_ffmpeg():
    """GUI 下弹说明并可选跳转下载页；返回退出码，便于 main() 直接返回。"""
    try:
        if messagebox.askyesno(APP_NAME, ffmpeg_missing_text() + "\n\n现在打开下载页？"):
            webbrowser.open(FFMPEG_DOWNLOAD_URL)
    except Exception:
        # 没有图形界面（纯 CLI / 无桌面环境）时不该因为弹窗失败而崩
        pass
    return 2

CFG_PATH = os.path.join(app_dir(), "config.json")

DEFAULT_CFG = {
    "preset": "movie", "quality": 58, "outmode": "same", "outdir": "",
    "lowload": True, "threads": 8, "resolution": "原始", "subs": False,
    "image_fmt": "webp", "audio_fmt": "opus", "video_abitrate": 160, "overwrite": False,
    "tonemap": True, "tonemap_curve": "hable", "tonemap_npl": 100,
}

# 音轨码率的安全区间：界面下拉是 96~256，CLI 传进来的值也要守住，
# 别让 999 这种数直接落到 -b:a 上（AAC 会被 ffmpeg 自己截断，但没人知道到底压成了多少）
AUDIO_BITRATE_RANGE = (32, 512)

# HDR→SDR 可选曲线。hable 压得最狠、暗部保留好；mobius 更线性、适合亮度跨度小的片子；
# reinhard 最保守；clip 直接切、最省算力但会硬切高光
TONEMAP_CURVES = ("hable", "mobius", "reinhard", "clip")

# ---------------------------------------------------------------- presets
PRESETS = {
    "movie":  {"label": "电影 / 真人（x265，画质优先）", "kind": "video"},
    "anim":   {"label": "动漫 / 番剧（x265，线条与平涂优化）", "kind": "video"},
    "compat": {"label": "兼容模式（x264，老设备也能播）", "kind": "video"},
    "fast":   {"label": "硬件极速（AMD HEVC，快 5~10 倍）", "kind": "video"},
    "audio":  {"label": "音频（Opus / AAC / MP3）", "kind": "audio"},
    "image":  {"label": "图片（WebP / JPEG / JXL）", "kind": "image"},
}

QUALITY_HINT = {
    "movie": "CRF {v} · {tag}", "anim": "CRF {v} · {tag}", "compat": "CRF {v} · {tag}",
    "fast": "QP {v} · {tag}", "audio": "{v} kbps · {tag}", "image": "质量 {v} · {tag}",
}


def quality_value(preset, q):
    """滑块 0~100 → 各预设的实际参数（越大画质越好）"""
    q = max(0, min(100, q))
    if preset in ("movie", "anim", "compat"):
        return int(round(30 - q * 12 / 100))          # 30 → 18
    if preset == "fast":
        return int(round(32 - q * 12 / 100))          # 32 → 20
    if preset == "audio":
        steps = [64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
        return steps[min(len(steps) - 1, q * len(steps) // 101)]
    if preset == "image":
        return int(round(55 + q * 40 / 100))          # 55 → 95
    return q


def quality_tag(preset, v):
    if preset in ("movie", "anim", "compat", "fast"):
        return "接近无损" if v <= 20 else ("高画质" if v <= 23 else ("平衡" if v <= 26 else "小体积"))
    if preset == "audio":
        return "高" if v >= 192 else ("中" if v >= 128 else "省流")
    return "高" if v >= 85 else ("中" if v >= 70 else "省流")


def file_kind(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in VIDEO_EXT:
        return "video"
    return None


def human(n):
    if n is None:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def probe(path):
    if not FFPROBE:
        return {}
    cmd = [FFPROBE, "-v", "error", "-show_entries",
           "format=duration,size:stream=codec_type,codec_name,width,height,bit_rate,pix_fmt,"
           "color_transfer,color_primaries,max_content_light_level",
           "-of", "json", path]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30,
                           creationflags=0x08000000)
        d = json.loads(p.stdout or "{}")
        info = {"duration": float(d.get("format", {}).get("duration") or 0),
                "size": int(d.get("format", {}).get("size") or 0), "has_audio": False}
        for s in d.get("streams", []):
            if s.get("codec_type") == "audio":
                info["has_audio"] = True
            if s.get("codec_type") == "video":
                info["w"], info["h"] = s.get("width"), s.get("height")
                info["pix_fmt"] = s.get("pix_fmt") or ""
                info["color_transfer"] = s.get("color_transfer") or ""
                info["color_primaries"] = s.get("color_primaries") or ""
                # 只在 HDR 源上才有，用来给 tonemap 的 npl 定白点
                info["max_cll"] = s.get("max_content_light_level") or 0
        return info
    except Exception:
        return {}


# ---------------------------------------------------------------- command
def is_hdr(job):
    """真 HDR 只看传输曲线：PQ(smpte2084) / HLG(arib-std-b67)。bt2020 广色域 + SDR 曲线不算。"""
    return (job.get("color_transfer") or "").lower() in HDR_TRANSFERS


def out_arg(path):
    """输出路径作为最后一个裸参数；文件名以 - 开头时 ffmpeg 会当选项，用 file: 前缀挡住。"""
    return "file:" + path if os.path.basename(path).startswith("-") else path


def unique_path(folder, base, ext, overwrite=False):
    """成品路径。overwrite=False 时同名就退到 xxx (1).mp4，绝不悄悄盖掉已有文件。"""
    out = os.path.join(folder, base + ext)
    if overwrite:
        return out
    n = 1
    while os.path.exists(out):
        out = os.path.join(folder, f"{base} ({n}){ext}")
        n += 1
    return out


def resolve_preset(kind, requested):
    """文件类型决定预设能用哪个。返回 (实际生效的预设, 是否被改写)。

    改成静默切换会让人以为参数生效了，所以调用方要能用第二个返回值给出提示。
    """
    if kind == "image":
        return "image", requested != "image"
    if kind == "audio":
        return "audio", requested != "audio"
    # 视频（以及识别不出来的文件按视频算）不能用音频/图片预设
    eff = "movie" if requested in ("audio", "image") else requested
    return eff, eff != requested


def clamp_abitrate(value, default=160):
    """音轨码率落在安全区间内；传了非法值就退回默认，不让它去撞 ffmpeg。"""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    lo, hi = AUDIO_BITRATE_RANGE
    return max(lo, min(hi, v))


def tonemap_filter(cfg, job=None):
    """HDR(PQ/HLG) → SDR 的滤镜链。

    npl 是「源的白点有多亮」：SDR 参考通常按 100 nit 算，HDR 母版常在 400~1000。
    cfg["tonemap_npl"] 可以是数字，也可以是 "auto"——auto 用 ffprobe 读到的
    max_content_light_level，读不到就退回 100。
    """
    curve = cfg.get("tonemap_curve") or "hable"
    if curve not in TONEMAP_CURVES:
        curve = "hable"
    npl = cfg.get("tonemap_npl", 100)
    if isinstance(npl, str) and npl.strip().lower() in ("auto", ""):
        npl = (job or {}).get("max_cll") or 100
    npl = max(100, min(4000, int(npl)))
    # desat 只在 hable 上关掉（默认 2 会把高光洗白）；其它曲线保留 ffmpeg 默认
    extra = ":desat=0" if curve == "hable" else ""
    return (f"zscale=t=linear:npl={npl},format=gbrpf32le,zscale=p=bt709,"
            f"tonemap={curve}{extra},zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def build_command(job, cfg, out_path):
    preset = job["preset"]
    q = cfg["quality"]
    v = quality_value(preset, q)
    low = cfg.get("lowload", True)
    threads = int(cfg.get("threads") or 8) if low else 0

    cmd = [FFMPEG, "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-nostats",
           "-i", job["path"]]

    if job["kind"] == "image":
        fmt = cfg.get("image_fmt", "webp")
        res = cfg.get("resolution")
        if res in ("1080p", "720p"):
            # 图片也吃「限制分辨率」：长边超了就等比缩，两个方向都写死 min 才不会被撑大
            limit = res[:-1]
            cmd += ["-vf", f"scale='min({limit},iw)':'min({limit},ih)':force_original_aspect_ratio=decrease"]
        if fmt == "webp":
            cmd += ["-c:v", "libwebp", "-quality", str(v), "-compression_level", "6", "-preset", "photo"]
        elif fmt == "jxl":
            cmd += ["-c:v", "libjxl", "-distance", f"{max(0.3, (100 - v) / 22):.2f}", "-effort", "7"]
        elif fmt == "png":
            cmd += ["-c:v", "png", "-compression_level", "9"]
        else:
            cmd += ["-c:v", "mjpeg", "-q:v", str(max(2, min(10, int((100 - v) / 6) + 2)))]
        cmd += ["-frames:v", "1", out_arg(out_path)]
        return cmd

    if job["kind"] == "audio":
        fmt = cfg.get("audio_fmt", "opus")
        if fmt == "aac":
            cmd += ["-vn", "-c:a", "aac", "-b:a", f"{v}k"]
        elif fmt == "mp3":
            cmd += ["-vn", "-c:a", "libmp3lame", "-b:a", f"{v}k"]
        else:
            cmd += ["-vn", "-c:a", "libopus", "-b:a", f"{min(v, 256)}k", "-vbr", "on"]
        cmd += [out_arg(out_path)]
        return cmd

    # video
    vf = []
    if cfg.get("resolution") in ("1080p", "720p"):
        vf.append(f"scale=-2:'min({cfg['resolution'][:-1]},ih)'")
    cmd += ["-map", "0:v:0", "-map", "0:a:0?"]

    hdr = is_hdr(job)
    tone = hdr and bool(cfg.get("tonemap", True))
    tenbit = job.get("pix_fmt") in TEN_BIT_PIXFMTS

    if preset == "anim":
        xp = f"log-level=error:pools={threads}:aq-mode=3:psy-rd=1.0:psy-rdoq=2.0:deblock=-1,-1"
        cmd += ["-c:v", "libx265", "-preset", "medium", "-crf", str(v),
                "-tune", "animation", "-x265-params", xp, "-tag:v", "hvc1"]
    elif preset == "movie":
        xp = f"log-level=error:pools={threads}:aq-mode=2:deblock=-1,-1"
        cmd += ["-c:v", "libx265", "-preset", "medium", "-crf", str(v),
                "-x265-params", xp, "-tag:v", "hvc1"]
    elif preset == "compat":
        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", str(v),
                "-profile:v", "high", "-pix_fmt", "yuv420p"]
        if threads:
            # x264 没有 x265 那种 pools 参数，低负载下直接限 threads
            cmd += ["-threads", str(threads)]
    else:  # fast：AMF 走驱动并行，不受线程池约束，低负载只体现为降优先级
        # AMF 的 -profile 是数字且按位深校验：10-bit 源要给 Main10(2)，否则会告警再自行纠正
        amf_profile = "2" if (tenbit and not tone) else "1"
        cmd += ["-c:v", "hevc_amf", "-rc", "cqp", "-qp_i", str(v), "-qp_p", str(v),
                "-quality", "balanced", "-profile:v", amf_profile, "-tag:v", "hvc1"]

    if tone:
        # HDR(PQ/HLG) → SDR：线性化 → 换 BT.709 原色 → 选定的曲线压高光 → 回到 BT.709 电视范围
        vf.append(tonemap_filter(cfg, job))
        cmd += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    elif preset in ("movie", "anim", "compat"):
        # 10-bit 源原样保留；x264 / 8-bit 源走 yuv420p
        vf.append("format=" + ("yuv420p10le" if tenbit and preset != "compat" else "yuv420p"))
        if hdr and tenbit and preset != "compat":
            # 不做 tonemap 就老老实实把 HDR 参数带出去，播放器才按 HDR 渲染
            cmd += ["-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc"]
    elif hdr and tenbit and preset == "fast":
        cmd += ["-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc"]

    if vf:
        cmd += ["-vf", ",".join(vf)]

    # 音轨：只有明确"无音轨"才 -an。未知（没装 ffprobe 或探测失败）交给 0:a:0? 可选映射，
    # 宁可让 ffmpeg 自己判断，也不要静默把声音丢掉。
    if job.get("has_audio") is False:
        cmd += ["-an"]
    elif job["ext_out"] == ".mp4":
        abr = clamp_abitrate(cfg.get("video_abitrate"))
        cmd += ["-c:a", "aac", "-b:a", f"{abr}k"]
    else:
        cmd += ["-c:a", "copy"]

    if job.get("subs") and job["ext_out"] == ".mkv":
        cmd += ["-map", "0:s?", "-c:s", "copy"]
    else:
        cmd += ["-sn"]

    cmd += ["-movflags", "+faststart"] if job["ext_out"] == ".mp4" else []
    cmd += [out_arg(out_path)]
    return cmd


def creation_flags(lowload):
    flags = 0x08000000  # CREATE_NO_WINDOW
    if lowload and os.name == "nt":
        flags |= 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS
    return flags


# ---------------------------------------------------------------- CLI
def attach_console():
    """GUI 子系统的 exe 从终端调用时，把输出接回父控制台。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
    except Exception:
        pass


def abitrate_arg(text):
    """argparse 的 --abitrate 校验：越界直接报错退出，别让 999 悄悄改协议行为。"""
    import argparse
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"音轨码率要整数（kbps），收到 {text!r}")
    lo, hi = AUDIO_BITRATE_RANGE
    if not lo <= v <= hi:
        raise argparse.ArgumentTypeError(f"音轨码率应在 {lo}~{hi} kbps 之间，收到 {v}")
    return v


def npl_arg(text):
    """tonemap 白点：数字（nit）或 auto。"""
    import argparse
    if str(text).strip().lower() == "auto":
        return "auto"
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"npl 要给数字（nit）或 auto，收到 {text!r}")
    if not 100 <= v <= 4000:
        raise argparse.ArgumentTypeError(f"npl 应在 100~4000 nit 之间，收到 {v}")
    return v


def run_cli(argv):
    import argparse
    if sys.stdout is None:
        attach_console()
    ap = argparse.ArgumentParser(prog="MediaSqueeze", description="命令行压制")
    ap.add_argument("input")
    ap.add_argument("-o", "--out")
    ap.add_argument("-p", "--preset", default="movie", choices=list(PRESETS))
    ap.add_argument("-q", "--quality", type=int, default=58)
    ap.add_argument("--abitrate", type=abitrate_arg, default=DEFAULT_CFG["video_abitrate"],
                    help=f"视频里 AAC 音轨的码率（kbps，{AUDIO_BITRATE_RANGE[0]}~{AUDIO_BITRATE_RANGE[1]}），默认 160")
    ap.add_argument("--overwrite", action="store_true",
                    help="输出路径已存在时直接覆盖；默认自动改名成 xxx (1).mp4")
    ap.add_argument("--no-tonemap", action="store_true",
                    help="HDR 源不做 HDR→SDR 色调映射（默认会转成 BT.709 SDR，HDR 屏上不必开）")
    ap.add_argument("--tonemap-curve", dest="tonemap_curve", default=DEFAULT_CFG["tonemap_curve"],
                    choices=list(TONEMAP_CURVES), help="HDR→SDR 曲线，默认 hable")
    ap.add_argument("--npl", type=npl_arg, default=DEFAULT_CFG["tonemap_npl"],
                    help="tonemap 的源白点（nit）或 auto（读 max_content_light_level），默认 100")
    ap.add_argument("--resolution", default=DEFAULT_CFG["resolution"], choices=["原始", "1080p", "720p"],
                    help="限制长边分辨率（视频与图片都生效），默认原始")
    ap.add_argument("--full-load", action="store_true", help="关闭低负载限制")
    a = ap.parse_args(argv)

    if not FFMPEG:
        # 没有引擎时给脚本一个可判读的结果，别让它摊成 subprocess 的 TypeError
        res = {"ok": False,
               "error": "找不到 ffmpeg：请放到程序目录 tools\\ 下，或设置 FFMPEG_PATH，或装进 PATH（下载："
                        + FFMPEG_DOWNLOAD_URL + "）"}
        try:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        except Exception:
            pass
        return 2

    kind = file_kind(a.input) or "video"
    requested = a.preset
    a.preset, rewritten = resolve_preset(kind, requested)
    if rewritten:
        # 静默改预设会让人以为参数生效了，这里明确说一声，同时留在 JSON 里可核对
        try:
            print(f"提示：文件类型是 {kind}，预设 -p {requested} 不适用，已按 {a.preset} 执行",
                  file=sys.stderr)
        except Exception:
            pass
    info = probe(a.input)
    ext = os.path.splitext(a.input)[1]
    if kind == "video":
        ext = ".mp4"
    elif kind == "audio":
        ext = {"aac": ".m4a", "mp3": ".mp3"}.get(DEFAULT_CFG["audio_fmt"], ".opus")
    else:
        ext = "." + DEFAULT_CFG["image_fmt"].replace("jpg", "jpeg")
    out = a.out
    if not out:
        # 显式给了 -o 就按它来；自动命名时默认避开已有文件，--overwrite 才覆盖
        stem = os.path.splitext(os.path.basename(a.input))[0] + "_min"
        folder = os.path.dirname(a.input)
        out = unique_path(folder or ".", stem, ext, overwrite=a.overwrite)

    job = {"path": a.input, "kind": kind, "preset": a.preset, "ext_out": ext,
           "has_audio": info.get("has_audio", False), "duration": info.get("duration", 0),
           "size": info.get("size", 0), "max_cll": info.get("max_cll", 0),
           "pix_fmt": info.get("pix_fmt", ""), "color_transfer": info.get("color_transfer", ""),
           "color_primaries": info.get("color_primaries", "")}
    cfg = dict(DEFAULT_CFG, quality=a.quality, lowload=not a.full_load,
               video_abitrate=a.abitrate, overwrite=a.overwrite, tonemap=not a.no_tonemap,
               tonemap_curve=a.tonemap_curve, tonemap_npl=a.npl, resolution=a.resolution)
    cmd = build_command(job, cfg, out)
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=creation_flags(cfg["lowload"]))
    ok = p.returncode == 0 and os.path.exists(out)
    res = {"ok": ok, "output": out if ok else None,
           "preset_requested": requested, "preset_effective": a.preset,
           "src_bytes": job["size"],
           "out_bytes": os.path.getsize(out) if ok else 0,
           "seconds": round(time.time() - t0, 1),
           "cmd": cmd}
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if ok else 1


# ---------------------------------------------------------------- GUI
class App:
    def __init__(self, root):
        self.root = root
        self.cfg = dict(DEFAULT_CFG)
        self.load_cfg()
        self.jobs = []
        self.worker = None
        self.cancel_flag = False
        self.current = None
        self.last_outdir = ""
        self.uiq = queue.Queue()
        self.probe_q = queue.Queue()
        self.prober = None

        root.title(f"{APP_NAME}  v{VERSION}")
        root.geometry("1040x680")
        root.minsize(900, 600)
        root.configure(bg="#f5f6f8")
        # 窗口与任务栏图标：icon.png 随包打进去；PhotoImage 必须留引用，否则会被回收
        try:
            icon_path = os.path.join(app_dir(), "icon.png")
            if os.path.isfile(icon_path):
                self._icon = tk.PhotoImage(file=icon_path)
                root.iconphoto(True, self._icon)
        except Exception:
            pass
        self.setup_style()
        self.build_ui()
        self.refresh_quality_label()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- config
    def load_cfg(self):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                self.cfg.update(json.load(f))
        except Exception:
            pass

    def save_cfg(self):
        try:
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # ---------- style
    def setup_style(self):
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure(".", font=("微软雅黑", 10), background="#f5f6f8")
        s.configure("Card.TFrame", background="#ffffff", relief="flat")
        s.configure("TLabel", background="#f5f6f8", foreground="#20242b")
        s.configure("Card.TLabel", background="#ffffff", foreground="#20242b")
        s.configure("Muted.TLabel", background="#ffffff", foreground="#7a8394", font=("微软雅黑", 9))
        s.configure("Title.TLabel", background="#f5f6f8", foreground="#11151c",
                    font=("微软雅黑", 16, "bold"))
        s.configure("Sub.TLabel", background="#f5f6f8", foreground="#7a8394", font=("微软雅黑", 9))
        s.configure("Accent.TButton", background="#2f6fed", foreground="#ffffff",
                    borderwidth=0, focusthickness=0, padding=(18, 9), font=("微软雅黑", 10, "bold"))
        s.map("Accent.TButton", background=[("active", "#1f5bd8"), ("disabled", "#a8bfee")])
        s.configure("TButton", background="#eef1f6", foreground="#20242b", borderwidth=0,
                    padding=(14, 8))
        s.map("TButton", background=[("active", "#e2e7f0")])
        s.configure("TCombobox", padding=4, arrowsize=14)
        s.configure("Treeview", background="#ffffff", fieldbackground="#ffffff",
                    rowheight=30, borderwidth=0, font=("微软雅黑", 9))
        s.configure("Treeview.Heading", background="#f0f3f8", foreground="#5a6474",
                    relief="flat", font=("微软雅黑", 9, "bold"))
        s.map("Treeview", background=[("selected", "#dfe9ff")], foreground=[("selected", "#11151c")])
        s.configure("Horizontal.TProgressbar", troughcolor="#edf0f5", background="#2f6fed",
                    borderwidth=0, thickness=6)

    # ---------- UI
    def build_ui(self):
        pad = {"padx": 22}
        head = ttk.Frame(self.root)
        head.pack(fill="x", pady=(18, 8), **pad)
        ttk.Label(head, text="轻压", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="  音视频 / 图片 压缩", style="Sub.TLabel").pack(side="left", pady=(6, 0))
        self.lbl_engine = ttk.Label(head, text="", style="Sub.TLabel")
        self.lbl_engine.pack(side="right", pady=(6, 0))

        # 设置卡片
        card = tk.Frame(self.root, bg="#ffffff", highlightthickness=1,
                        highlightbackground="#e6e9ef")
        card.pack(fill="x", **pad)
        inner = ttk.Frame(card, style="Card.TFrame")
        inner.pack(fill="x", padx=18, pady=14)
        inner.columnconfigure(1, weight=1)

        ttk.Label(inner, text="压制预设", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self.var_preset = tk.StringVar()
        self.cbo_preset = ttk.Combobox(inner, textvariable=self.var_preset, state="readonly",
                                       values=[v["label"] for v in PRESETS.values()], width=42)
        self.cbo_preset.grid(row=0, column=1, sticky="w", padx=(12, 22))
        self.cbo_preset.current(list(PRESETS).index(self.cfg.get("preset", "movie"))
                                if self.cfg.get("preset") in PRESETS else 0)
        self.cbo_preset.bind("<<ComboboxSelected>>", self.on_preset)

        ttk.Label(inner, text="画质", style="Card.TLabel").grid(row=0, column=2, sticky="e")
        self.var_q = tk.IntVar(value=int(self.cfg.get("quality", 58)))
        self.scale = ttk.Scale(inner, from_=0, to=100, variable=self.var_q,
                               command=lambda _=None: self.refresh_quality_label(), length=200)
        self.scale.grid(row=0, column=3, sticky="w", padx=(10, 10))
        self.lbl_q = ttk.Label(inner, text="", style="Card.TLabel", width=100 // 7)
        self.lbl_q.grid(row=0, column=4, sticky="w")

        ttk.Label(inner, text="输出到", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=(14, 0))
        self.var_out = tk.StringVar(value="与源文件同目录")
        self.cbo_out = ttk.Combobox(inner, textvariable=self.var_out, state="readonly",
                                    values=["与源文件同目录", "指定文件夹…"], width=42)
        self.cbo_out.grid(row=1, column=1, sticky="w", padx=(12, 22), pady=(14, 0))
        self.cbo_out.bind("<<ComboboxSelected>>", self.on_outmode)
        if self.cfg.get("outmode") == "dir" and self.cfg.get("outdir"):
            self.var_out.set("指定文件夹…")

        self.var_low = tk.BooleanVar(value=bool(self.cfg.get("lowload", True)))
        chk = ttk.Checkbutton(inner, text="低负载模式（限线程 + 降优先级）", variable=self.var_low,
                              command=self.on_lowload)
        chk.grid(row=1, column=2, columnspan=2, sticky="w", pady=(14, 0))
        ttk.Label(inner, text="适合长时间挂机，避免整机高负载", style="Muted.TLabel").grid(
            row=1, column=4, sticky="w", pady=(14, 0))

        aux = ttk.Frame(inner, style="Card.TFrame")
        aux.grid(row=2, column=0, columnspan=5, sticky="w", pady=(12, 0))
        ttk.Label(aux, text="图片格式", style="Card.TLabel").pack(side="left")
        self.var_imgfmt = tk.StringVar(value=self.cfg.get("image_fmt", "webp"))
        cbo_img = ttk.Combobox(aux, textvariable=self.var_imgfmt, state="readonly", width=8,
                               values=["webp", "jpg", "jxl", "png"])
        cbo_img.pack(side="left", padx=(8, 18))
        cbo_img.bind("<<ComboboxSelected>>", lambda e: self.on_aux())
        ttk.Label(aux, text="音频格式", style="Card.TLabel").pack(side="left")
        self.var_audiofmt = tk.StringVar(value=self.cfg.get("audio_fmt", "opus"))
        cbo_aud = ttk.Combobox(aux, textvariable=self.var_audiofmt, state="readonly", width=8,
                               values=["opus", "aac", "mp3"])
        cbo_aud.pack(side="left", padx=(8, 18))
        cbo_aud.bind("<<ComboboxSelected>>", lambda e: self.on_aux())
        ttk.Label(aux, text="限制分辨率", style="Card.TLabel").pack(side="left")
        self.var_res = tk.StringVar(value=self.cfg.get("resolution", "原始"))
        cbo_res = ttk.Combobox(aux, textvariable=self.var_res, state="readonly", width=8,
                               values=["原始", "1080p", "720p"])
        cbo_res.pack(side="left", padx=(8, 18))
        cbo_res.bind("<<ComboboxSelected>>", lambda e: self.on_aux())
        self.var_subs = tk.BooleanVar(value=bool(self.cfg.get("subs", False)))
        ttk.Checkbutton(aux, text="保留字幕（输出 MKV）", variable=self.var_subs,
                        command=self.on_aux).pack(side="left")

        aux2 = ttk.Frame(inner, style="Card.TFrame")
        aux2.grid(row=3, column=0, columnspan=5, sticky="w", pady=(10, 0))
        ttk.Label(aux2, text="音轨码率", style="Card.TLabel").pack(side="left")
        self.var_abr = tk.StringVar(value=str(self.cfg.get("video_abitrate", 160)))
        cbo_abr = ttk.Combobox(aux2, textvariable=self.var_abr, state="readonly", width=8,
                               values=["96", "128", "160", "192", "256"])
        cbo_abr.pack(side="left", padx=(8, 18))
        cbo_abr.bind("<<ComboboxSelected>>", lambda e: self.on_aux())
        ttk.Label(aux2, text="视频里 AAC 音轨的码率；音频预设的码率仍由画质滑块决定",
                  style="Muted.TLabel").pack(side="left", padx=(0, 18))
        self.var_ow = tk.BooleanVar(value=bool(self.cfg.get("overwrite", False)))
        ttk.Checkbutton(aux2, text="同名成品直接覆盖", variable=self.var_ow,
                        command=self.on_aux).pack(side="left")
        ttk.Label(aux2, text="（默认自动改名，不覆盖）", style="Muted.TLabel").pack(side="left", padx=(6, 0))

        aux3 = ttk.Frame(inner, style="Card.TFrame")
        aux3.grid(row=4, column=0, columnspan=5, sticky="w", pady=(10, 0))
        self.var_tm = tk.BooleanVar(value=bool(self.cfg.get("tonemap", True)))
        ttk.Checkbutton(aux3, text="HDR→SDR 色调映射", variable=self.var_tm,
                        command=self.on_aux).pack(side="left")
        self.var_curve = tk.StringVar(value=self.cfg.get("tonemap_curve", "hable"))
        cbo_curve = ttk.Combobox(aux3, textvariable=self.var_curve, state="readonly", width=9,
                                 values=list(TONEMAP_CURVES))
        cbo_curve.pack(side="left", padx=(8, 0))
        cbo_curve.bind("<<ComboboxSelected>>", lambda e: self.on_aux())
        ttk.Label(aux3, text="HDR10 / HLG 源转成 BT.709 SDR（曲线见左）；"
                             "HDR 屏上看原片就别勾，改了只对后续任务生效",
                  style="Muted.TLabel").pack(side="left", padx=(8, 0))

        # 队列
        listwrap = tk.Frame(self.root, bg="#ffffff", highlightthickness=1,
                            highlightbackground="#e6e9ef")
        listwrap.pack(fill="both", expand=True, padx=22, pady=12)

        bar = ttk.Frame(listwrap, style="Card.TFrame")
        bar.pack(fill="x", padx=14, pady=(10, 6))
        ttk.Label(bar, text="任务队列", style="Card.TLabel",
                  font=("微软雅黑", 10, "bold")).pack(side="left")
        self.lbl_hint = ttk.Label(bar, text="把文件或文件夹拖进窗口即可添加", style="Muted.TLabel")
        self.lbl_hint.pack(side="left", padx=12)
        ttk.Button(bar, text="清空", command=self.clear_jobs).pack(side="right")

        cols = ("name", "kind", "meta", "size", "status", "out", "save")
        self.tree = ttk.Treeview(listwrap, columns=cols, show="headings", selectmode="extended")
        for c, t, w, a in (("name", "文件", 330, "w"), ("kind", "类型", 60, "center"),
                           ("meta", "信息", 150, "w"), ("size", "原始", 90, "e"),
                           ("status", "状态", 150, "w"), ("out", "压缩后", 90, "e"),
                           ("save", "节省", 80, "e")):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor=a, stretch=(c in ("name", "meta")))
        self.tree.pack(fill="both", expand=True, padx=14, pady=(0, 6))
        self.tree.bind("<Double-1>", self.open_selected)

        # 进度
        prog = ttk.Frame(listwrap, style="Card.TFrame")
        prog.pack(fill="x", padx=14, pady=(0, 12))
        self.pb = ttk.Progressbar(prog, mode="determinate", maximum=100)
        self.pb.pack(fill="x")
        self.lbl_prog = ttk.Label(prog, text="就绪", style="Muted.TLabel")
        self.lbl_prog.pack(anchor="w", pady=(4, 0))

        # 底部按钮
        bottom = ttk.Frame(self.root)
        bottom.pack(fill="x", padx=22, pady=(0, 16))
        ttk.Button(bottom, text="添加文件", command=self.pick_files).pack(side="left")
        ttk.Button(bottom, text="添加文件夹", command=self.pick_folder).pack(side="left", padx=8)
        ttk.Button(bottom, text="移除选中", command=self.remove_selected).pack(side="left")
        ttk.Button(bottom, text="打开输出目录", command=self.open_outdir).pack(side="left", padx=8)
        self.btn_start = ttk.Button(bottom, text="开始压制", style="Accent.TButton",
                                    command=self.start)
        self.btn_start.pack(side="right")
        ttk.Button(bottom, text="停止", command=self.stop).pack(side="right", padx=8)

        engine_label = "引擎：" + os.path.basename(FFMPEG or "未找到 ffmpeg")
        if not FFPROBE:
            engine_label += "  ·  ffprobe 缺失：音轨与时长未知"
        self.lbl_engine.config(text=engine_label)
        if HAS_DND:
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", self.on_drop)
        else:
            self.lbl_hint.config(text="把文件拖进来，或点左下角添加")

        self.log = []  # 最近错误
        self.root.after(200, self.tick)

    # ---------- events
    def on_preset(self, _=None):
        idx = self.cbo_preset.current()
        key = list(PRESETS)[idx]
        self.cfg["preset"] = key
        self.refresh_quality_label()
        self.save_cfg()

    def refresh_quality_label(self):
        if not hasattr(self, "lbl_q"):
            return
        key = list(PRESETS)[self.cbo_preset.current()]
        q = int(self.var_q.get())
        # 滑块是画质的唯一真源：不写回 cfg，编码就会继续用 config.json 里的旧值
        self.cfg["quality"] = q
        v = quality_value(key, q)
        tag = quality_tag(key, v)
        text = QUALITY_HINT[key].format(v=v, tag=tag)
        if key == "image" and self.cfg.get("image_fmt") == "png":
            text = "PNG 无损 · 不吃画质滑块"
        elif key == "audio" and self.cfg.get("audio_fmt") == "opus" and v > 256:
            text = f"{v}→256 kbps（Opus 上限）· {tag}"
        self.lbl_q.config(text=text)

    def on_outmode(self, _=None):
        if self.var_out.get().startswith("指定"):
            d = filedialog.askdirectory(title="选择输出文件夹")
            if d:
                self.cfg["outmode"], self.cfg["outdir"] = "dir", d
            else:
                self.var_out.set("与源文件同目录")
                self.cfg["outmode"] = "same"
        else:
            self.cfg["outmode"] = "same"
        self.save_cfg()

    def on_lowload(self):
        self.cfg["lowload"] = bool(self.var_low.get())
        self.save_cfg()

    def on_aux(self):
        self.cfg["image_fmt"] = self.var_imgfmt.get()
        self.cfg["audio_fmt"] = self.var_audiofmt.get()
        self.cfg["resolution"] = self.var_res.get()
        self.cfg["subs"] = bool(self.var_subs.get())
        try:
            self.cfg["video_abitrate"] = int(self.var_abr.get())
        except (ValueError, AttributeError):
            self.cfg["video_abitrate"] = 160
        self.cfg["overwrite"] = bool(self.var_ow.get())
        self.cfg["tonemap"] = bool(self.var_tm.get())
        curve = self.var_curve.get()
        self.cfg["tonemap_curve"] = curve if curve in TONEMAP_CURVES else "hable"
        self.save_cfg()
        self.refresh_quality_label()

    def on_drop(self, event):
        paths = self.root.tk.splitlist(event.data)
        self.add_paths(paths)

    def add_paths(self, paths):
        files = []
        for p in paths:
            p = p.strip("{}")
            if os.path.isdir(p):
                for name in sorted(os.listdir(p)):
                    fp = os.path.join(p, name)
                    if os.path.isfile(fp) and file_kind(fp):
                        files.append(fp)
            elif os.path.isfile(p) and file_kind(p):
                files.append(p)
        if not files:
            self.lbl_hint.config(text="没有可识别的音视频 / 图片文件")
            return
        added = 0
        for f in files:
            if any(j["path"] == f for j in self.jobs):
                continue
            kind = file_kind(f)
            try:
                size = os.path.getsize(f)
            except OSError:
                size = 0
            # 先排队、后探测：探测要起 ffprobe，30 s 超时/个，放在 UI 线程里批量添加会冻界面
            job = {"path": f, "kind": kind, "status": "探测中", "out": None, "out_size": 0,
                   "size": size, "meta": "识别中…", "duration": 0, "has_audio": None,
                   "pix_fmt": "", "color_transfer": "", "color_primaries": "", "max_cll": 0,
                   "progress": 0, "iid": None}
            job["iid"] = self.tree.insert("", "end", values=(
                os.path.basename(f), {"video": "视频", "audio": "音频", "image": "图片"}[kind],
                "识别中…", human(size), "探测中", "-", "-"))
            self.jobs.append(job)
            self.probe_q.put(job)
            added += 1
        self.lbl_hint.config(text=f"已添加 {added} 个文件")
        self.start_prober()

    def start_prober(self):
        if self.prober is not None and self.prober.is_alive():
            return
        self.prober = threading.Thread(target=self.probe_loop, daemon=True)
        self.prober.start()

    def probe_loop(self):
        """后台补元信息；探测失败也只是一列显示不出来，不影响压制。"""
        while True:
            try:
                job = self.probe_q.get(timeout=0.5)
            except queue.Empty:
                if self.probe_q.empty():
                    return
                continue
            info = probe(job["path"])
            if info:
                job["size"] = info.get("size") or job["size"]
                job["duration"] = info.get("duration", 0)
                job["has_audio"] = info.get("has_audio")
                job["pix_fmt"] = info.get("pix_fmt", "")
                job["color_transfer"] = info.get("color_transfer", "")
                job["color_primaries"] = info.get("color_primaries", "")
                job["max_cll"] = info.get("max_cll", 0)
                if job["kind"] == "video":
                    w, h = info.get("w"), info.get("h")
                    dims = f"{w}x{h}" if w and h else "分辨率未知"
                    job["meta"] = f"{dims} · {info.get('duration', 0):.0f}s"
                elif job["kind"] == "audio":
                    job["meta"] = f"{info.get('duration', 0):.0f}s"
                else:
                    w, h = info.get("w"), info.get("h")
                    job["meta"] = f"{w}x{h}" if w and h else "-"
            else:
                job["meta"] = "探测失败"
            if job["status"] == "探测中":
                job["status"] = "等待"
            self.update_row(job)

    def pick_files(self):
        types = [("媒体文件", "*.mp4 *.mkv *.mov *.avi *.ts *.m2ts *.webm *.flv *.wmv "
                             "*.mp3 *.flac *.wav *.m4a *.aac *.ogg *.opus "
                             "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff *.jxl *.avif"),
                 ("所有文件", "*.*")]
        fs = filedialog.askopenfilenames(title="选择文件", filetypes=types)
        if fs:
            self.add_paths(list(fs))

    def pick_folder(self):
        d = filedialog.askdirectory(title="选择文件夹（只扫描第一层）")
        if d:
            self.add_paths([d])

    def remove_selected(self):
        for iid in self.tree.selection():
            for j in list(self.jobs):
                if j["iid"] == iid and j is not self.current:
                    if self.worker:
                        # 运行时只做标记：待压任务已被本轮快照捕获，删了行也会被压
                        j["removed"] = True
                    else:
                        self.jobs.remove(j)
                    self.tree.delete(iid)
                    break

    def clear_jobs(self):
        if self.worker:
            return
        self.jobs.clear()
        for i in self.tree.get_children():
            self.tree.delete(i)
        self.pb["value"] = 0
        self.lbl_prog.config(text="就绪")

    def open_selected(self, _=None):
        """双击任务行：失败看原因，成功打开成品。"""
        sel = self.tree.selection()
        if not sel:
            return
        for j in self.jobs:
            if j["iid"] != sel[0]:
                continue
            if j.get("err"):
                messagebox.showerror(
                    APP_NAME,
                    "{}\n\n状态：{}\n\n{}".format(os.path.basename(j["path"]), j.get("status", ""), j["err"]))
                return
            if j.get("out") and os.path.exists(j["out"]):
                os.startfile(j["out"])
                return

    def open_outdir(self):
        d = self.last_outdir or (self.cfg.get("outdir") if self.cfg.get("outmode") == "dir" else "")
        if d and os.path.isdir(d):
            os.startfile(d)

    # ---------- run
    def start(self):
        if self.worker:
            return
        pending = [j for j in self.jobs if j["status"] in ("等待", "探测中")]
        if not pending:
            messagebox.showinfo(APP_NAME, "没有待压制的任务，先添加文件吧。")
            return
        if not FFMPEG:
            prompt_missing_ffmpeg()
            return
        self.cfg["quality"] = int(self.var_q.get())
        self.save_cfg()
        self.cancel_flag = False
        self.btn_start.state(["disabled"])
        preset_key = list(PRESETS)[self.cbo_preset.current()]
        self.worker = threading.Thread(target=self.run_queue, args=(pending, preset_key), daemon=True)
        self.worker.start()

    def stop(self):
        self.cancel_flag = True
        if self.current and self.current.get("proc"):
            try:
                self.current["proc"].kill()
            except Exception:
                pass
        self.lbl_prog.config(text="正在停止…")

    def on_close(self):
        """关窗先收尾：停掉当前 ffmpeg 并删半成品，别留孤儿进程继续烧 CPU、继续写盘。"""
        if self.worker:
            self.cancel_flag = True
            job = self.current or {}
            proc = job.get("proc")
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            out = job.get("out_target")
            if out:
                try:
                    if os.path.exists(out):
                        os.remove(out)
                except Exception:
                    pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def out_path_for(self, job):
        base = os.path.splitext(os.path.basename(job["path"]))[0] + "_min"
        if job["kind"] == "image":
            ext = "." + self.cfg.get("image_fmt", "webp").replace("jpg", "jpeg")
        elif job["kind"] == "audio":
            ext = {"aac": ".m4a", "mp3": ".mp3"}.get(self.cfg.get("audio_fmt", "opus"), ".opus")
        else:
            ext = ".mkv" if self.cfg.get("subs") else ".mp4"
        folder = os.path.dirname(job["path"])
        if self.cfg.get("outmode") == "dir" and self.cfg.get("outdir"):
            folder = self.cfg["outdir"]
        os.makedirs(folder, exist_ok=True)
        return unique_path(folder, base, ext, bool(self.cfg.get("overwrite")))

    def run_queue(self, jobs, preset_key):
        done = failed = skipped = 0
        try:
            for idx, j in enumerate(jobs):
                if self.cancel_flag:
                    break
                if j.get("removed"):
                    skipped += 1
                    continue
                try:
                    if j["kind"] == "image" and preset_key != "image":
                        job_preset = "image"
                    elif j["kind"] == "audio" and preset_key != "audio":
                        job_preset = "audio"
                    elif j["kind"] == "video" and preset_key in ("audio", "image"):
                        job_preset = "movie"
                    else:
                        job_preset = preset_key
                    j["preset"] = job_preset
                    out = self.out_path_for(j)
                    j["ext_out"] = os.path.splitext(out)[1]
                    j["subs"] = bool(self.cfg.get("subs"))
                    cmd = build_command(j, self.cfg, out)
                    self.run_one(j, cmd, out)
                except Exception as e:
                    # 单个任务出错（目录不可写、盘符消失、路径失效）不该拖垮整批
                    j["status"] = "失败"
                    j["err"] = f"准备任务时出错：{e}"
                    self.update_row(j)

                if j["status"] == "已取消":
                    break
                if j["status"].startswith("完成"):
                    done += 1
                else:
                    failed += 1
                if self.cancel_flag:
                    break
                if self.cfg.get("lowload") and idx < len(jobs) - 1:
                    time.sleep(3)      # 任务之间留散热空档；最后一个任务后不必再等
        finally:
            # 无论怎么退出（含异常），都要把界面恢复成可再点「开始压制」
            self.worker = None
            self.current = None
            self.uiq.put(("done", self.done_text(done, failed, skipped)))

    def done_text(self, done, failed, skipped):
        if self.cancel_flag:
            return f"已停止：完成 {done}，失败 {failed}，其余未处理"
        parts = [f"完成 {done}"]
        if failed:
            parts.append(f"失败 {failed}")
        if skipped:
            parts.append(f"跳过 {skipped}")
        return "全部处理完毕：" + "，".join(parts)

    def run_one(self, job, cmd, out):
        job["status"] = "编码中"
        job["progress"] = 0
        job["out_target"] = out
        self.current = job
        self.log = []
        self.last_outdir = os.path.dirname(out)
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    bufsize=1, creationflags=creation_flags(self.cfg.get("lowload")))
            job["proc"] = proc

            def drain():
                for line in proc.stderr:
                    self.log.append(line.rstrip())
                    if len(self.log) > 60:
                        self.log.pop(0)

            threading.Thread(target=drain, daemon=True).start()
            dur = job.get("duration") or 0
            for line in proc.stdout:
                if self.cancel_flag:
                    break
                line = line.strip()
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k == "out_time_us" and dur:
                    try:
                        job["progress"] = min(99, int(int(v) / 1e6 / dur * 100))
                    except Exception:
                        pass
                elif k == "speed":
                    job["speed"] = v
            proc.wait()
        except Exception as e:
            job["status"] = "失败"
            job["err"] = str(e)
            self.update_row(job)
            return

        if self.cancel_flag:
            # 取消时 ffmpeg 已写出半成品，删掉免得下次同名任务变成 xxx (1).mp4
            try:
                if os.path.exists(out):
                    os.remove(out)
            except Exception:
                pass
            job["status"] = "已取消"
            self.update_row(job)
            return
        if proc.returncode == 0 and os.path.exists(out):
            job["out"] = out
            job["out_size"] = os.path.getsize(out)
            job["progress"] = 100
            job["status"] = "完成"
            if job["out_size"] > job["size"]:
                job["status"] = "完成（变大）"
        else:
            job["status"] = "失败"
            job["err"] = "\n".join(self.log[-6:])
        self.update_row(job)

    def update_row(self, job):
        self.uiq.put(("row", job))

    def apply_row(self, job):
        save = "-"
        if job.get("out_size") and job.get("size"):
            pct = (1 - job["out_size"] / job["size"]) * 100
            save = f"{pct:.0f}%"
        try:
            self.tree.item(job["iid"], values=(
                os.path.basename(job["path"]),
                {"video": "视频", "audio": "音频", "image": "图片"}[job["kind"]],
                job["meta"], human(job["size"]), job["status"],
                human(job["out_size"]) if job.get("out_size") else "-", save))
            self.tree.see(job["iid"])
        except tk.TclError:
            # 行已被「移除选中」删掉，按无声忽略处理；不能让它把 tick 循环打断
            pass

    def tick(self):
        try:
            try:
                while True:
                    kind, payload = self.uiq.get_nowait()
                    if kind == "row":
                        self.apply_row(payload)
                    elif kind == "done":
                        self.btn_start.state(["!disabled"])
                        self.lbl_prog.config(text=payload)
                        if not self.cancel_flag:
                            self.pb["value"] = 100
            except queue.Empty:
                pass
            j = self.current
            if j and j.get("status") == "编码中":
                self.pb["value"] = j.get("progress", 0)
                sp = j.get("speed", "")
                self.lbl_prog.config(
                    text=f"{os.path.basename(j['path'])}  {j.get('progress', 0)}%  {sp}")
                try:
                    self.tree.item(j["iid"], values=(
                        os.path.basename(j["path"]),
                        {"video": "视频", "audio": "音频", "image": "图片"}[j["kind"]],
                        j["meta"], human(j["size"]), f"编码中 {j.get('progress', 0)}%", "-", "-"))
                except tk.TclError:
                    pass
        finally:
            # 刷新循环无条件续上：任何一次异常都不该让进度条与按钮永久冻住
            self.root.after(300, self.tick)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        return run_cli(sys.argv[2:])
    if sys.stdout is None:
        attach_console()          # 打包成 windowed exe 后，--selftest 也要能打印
    if not FFMPEG:
        return prompt_missing_ffmpeg()
    root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
    App(root)
    if "--selftest" in sys.argv:
        root.update_idletasks()
        root.update()
        try:
            print("SELFTEST OK", root.winfo_width(), root.winfo_height(),
                  "ffmpeg=", FFMPEG, "dnd=", HAS_DND)
        except Exception:
            pass
        root.destroy()
        return 0
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
