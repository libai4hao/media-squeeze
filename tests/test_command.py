# -*- coding: utf-8 -*-
"""命令构造的离线单测：这层是纯函数，最该被钉住。

跑法（仓库根目录）：python -m unittest discover -s tests -v
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "app"))

import app as A  # noqa: E402

JOB_V = {"path": os.path.join("sample", "a.mp4"), "kind": "video", "preset": "movie",
         "ext_out": ".mp4", "has_audio": True, "pix_fmt": "yuv420p"}
CFG = dict(A.DEFAULT_CFG)
OUT = os.path.join("sample", "a_min.mp4")


def crf_of(cmd):
    return cmd[cmd.index("-crf") + 1]


class QualityTest(unittest.TestCase):
    def test_slider_reaches_crf(self):
        """画质滑块必须真的落到 -crf 上（v1.0 的 P0：只改标签不改命令）"""
        self.assertEqual(crf_of(A.build_command(JOB_V, dict(CFG, quality=90), OUT)), "19")
        self.assertEqual(crf_of(A.build_command(JOB_V, dict(CFG, quality=58), OUT)), "23")
        self.assertEqual(crf_of(A.build_command(JOB_V, dict(CFG, quality=0), OUT)), "30")

    def test_monotonic(self):
        """滑块越大，CRF 必须越小（画质越高）"""
        vals = [A.quality_value("movie", q) for q in range(0, 101, 5)]
        self.assertEqual(vals, sorted(vals, reverse=True))
        self.assertEqual(A.quality_value("movie", 0), 30)
        self.assertEqual(A.quality_value("movie", 100), 18)

    def test_image_quality_maps_to_encoder(self):
        job = {"path": "a.png", "kind": "image", "preset": "image", "ext_out": ".webp"}
        cmd = A.build_command(job, dict(CFG, quality=100, image_fmt="webp"), "o.webp")
        self.assertEqual(cmd[cmd.index("-quality") + 1], "95")

    def test_png_ignores_quality(self):
        """PNG 是无损，命令里不该出现假的 -quality"""
        job = {"path": "a.png", "kind": "image", "preset": "image", "ext_out": ".png"}
        cmd = A.build_command(job, dict(CFG, quality=10, image_fmt="png"), "o.png")
        self.assertNotIn("-quality", cmd)


class AudioTest(unittest.TestCase):
    def test_unknown_audio_is_not_muted(self):
        """探测失败（has_audio=None）时不能静默 -an，否则产出无声"""
        job = dict(JOB_V, has_audio=None)
        cmd = A.build_command(job, CFG, OUT)
        self.assertNotIn("-an", cmd)
        self.assertIn("0:a:0?", cmd)

    def test_no_audio_still_muted(self):
        job = dict(JOB_V, has_audio=False)
        self.assertIn("-an", A.build_command(job, CFG, OUT))

    def test_mp4_audio_transcodes_to_aac(self):
        cmd = A.build_command(JOB_V, CFG, OUT)
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")

    def test_mkv_audio_copied(self):
        job = dict(JOB_V, ext_out=".mkv", subs=True)
        cmd = A.build_command(job, CFG, os.path.join("sample", "a_min.mkv"))
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "copy")

    def test_audio_preset_ignores_video_audio_fmt(self):
        """「音频格式」下拉只该影响音频预设，不该越权改视频音轨"""
        cmd = A.build_command(JOB_V, dict(CFG, audio_fmt="opus"), OUT)
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")

    def test_opus_cap(self):
        job = {"path": "a.flac", "kind": "audio", "preset": "audio", "ext_out": ".opus"}
        cmd = A.build_command(job, dict(CFG, quality=100, audio_fmt="opus"), "o.opus")
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "256k")


class CodecTest(unittest.TestCase):
    def test_tenbit_kept_for_x265(self):
        job = dict(JOB_V, pix_fmt="yuv420p10le")
        cmd = A.build_command(job, CFG, OUT)
        self.assertEqual(cmd[cmd.index("-vf") + 1], "format=yuv420p10le")

    def test_tenbit_downcast_for_x264(self):
        job = dict(JOB_V, preset="compat", pix_fmt="yuv420p10le")
        cmd = A.build_command(job, CFG, OUT)
        self.assertIn("format=yuv420p", cmd)

    def test_lowload_limits_threads(self):
        cmd = A.build_command(JOB_V, dict(CFG, lowload=True, threads=8), OUT)
        self.assertIn("pools=8", cmd[cmd.index("-x265-params") + 1])
        cmd = A.build_command(dict(JOB_V, preset="compat"), dict(CFG, lowload=True), OUT)
        self.assertEqual(cmd[cmd.index("-threads") + 1], "8")

    def test_full_load_has_no_thread_cap(self):
        cmd = A.build_command(dict(JOB_V, preset="compat"), dict(CFG, lowload=False), OUT)
        self.assertNotIn("-threads", cmd)

    def test_subtitle_map_only_for_mkv(self):
        job = dict(JOB_V, ext_out=".mkv", subs=True)
        self.assertIn("0:s?", A.build_command(job, CFG, "o.mkv"))
        job = dict(JOB_V, ext_out=".mp4", subs=True)
        self.assertNotIn("0:s?", A.build_command(job, CFG, OUT))


class PathTest(unittest.TestCase):
    def test_dash_filename_guarded(self):
        """文件名以 - 开头时，输出不能被 ffmpeg 当选项"""
        job = {"path": "-a.png", "kind": "image", "preset": "image", "ext_out": ".webp"}
        cmd = A.build_command(job, dict(CFG, image_fmt="webp"), os.path.join("sample", "-a_min.webp"))
        self.assertTrue(cmd[-1].startswith("file:"))

    def test_normal_path_untouched(self):
        cmd = A.build_command(JOB_V, CFG, OUT)
        self.assertEqual(cmd[-1], OUT)


class AudioBitrateTest(unittest.TestCase):
    def test_default_160(self):
        cmd = A.build_command(JOB_V, CFG, OUT)
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "160k")

    def test_configurable(self):
        """视频里的 AAC 音轨码率要能被界面/CLI 改，不能再写死"""
        cmd = A.build_command(JOB_V, dict(CFG, video_abitrate=256), OUT)
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "256k")

    def test_no_audio_skips_bitrate(self):
        cmd = A.build_command(dict(JOB_V, has_audio=False), dict(CFG, video_abitrate=256), OUT)
        self.assertIn("-an", cmd)
        self.assertNotIn("-b:a", cmd)


class OverwriteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.existing = os.path.join(self.dir, "a_min.mp4")
        open(self.existing, "w").close()

    def test_default_renames(self):
        out = A.unique_path(self.dir, "a_min", ".mp4", overwrite=False)
        self.assertTrue(out.endswith("a_min (1).mp4"))
        self.assertTrue(os.path.exists(self.existing))

    def test_overwrite_hits_same_path(self):
        out = A.unique_path(self.dir, "a_min", ".mp4", overwrite=True)
        self.assertEqual(out, self.existing)


class HdrTest(unittest.TestCase):
    HDR = dict(JOB_V, pix_fmt="yuv420p10le", color_transfer="smpte2084", color_primaries="bt2020")

    def test_is_hdr_only_on_pq_hlg(self):
        self.assertTrue(A.is_hdr(self.HDR))
        self.assertTrue(A.is_hdr(dict(JOB_V, color_transfer="arib-std-b67")))
        self.assertFalse(A.is_hdr(dict(JOB_V, color_transfer="bt709", color_primaries="bt2020")))
        self.assertFalse(A.is_hdr(JOB_V))

    def test_tonemap_default_on(self):
        cmd = A.build_command(self.HDR, CFG, OUT)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("tonemap=hable", vf)
        self.assertTrue(vf.endswith("format=yuv420p"))
        self.assertEqual(cmd[cmd.index("-color_trc") + 1], "bt709")

    def test_tonemap_off_keeps_tenbit(self):
        cmd = A.build_command(self.HDR, dict(CFG, tonemap=False), OUT)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertNotIn("tonemap", vf)
        self.assertTrue(vf.endswith("format=yuv420p10le"))
        self.assertEqual(cmd[cmd.index("-color_trc") + 1], "smpte2084")

    def test_sdr_tenbit_not_tonemapped(self):
        """广色域但 SDR 曲线的 10-bit 源不该被 hable 曲线压一遍"""
        job = dict(JOB_V, pix_fmt="yuv420p10le", color_transfer="bt709")
        vf = A.build_command(job, CFG, OUT)[A.build_command(job, CFG, OUT).index("-vf") + 1]
        self.assertNotIn("tonemap", vf)

    def test_compat_is_eight_bit(self):
        job = dict(self.HDR, preset="compat")
        vf = A.build_command(job, CFG, OUT)[3:][A.build_command(job, CFG, OUT)[3:].index("-vf") + 1]
        self.assertTrue(vf.endswith("format=yuv420p"))


class AmfProfileTest(unittest.TestCase):
    def test_tenbit_gets_main10(self):
        job = dict(JOB_V, preset="fast", pix_fmt="yuv420p10le")
        cmd = A.build_command(job, CFG, OUT)
        self.assertEqual(cmd[cmd.index("-profile:v") + 1], "2")

    def test_eightbit_gets_main(self):
        job = dict(JOB_V, preset="fast", pix_fmt="yuv420p")
        cmd = A.build_command(job, CFG, OUT)
        self.assertEqual(cmd[cmd.index("-profile:v") + 1], "1")

    def test_tonemapped_hdr_gets_main(self):
        job = dict(JOB_V, preset="fast", pix_fmt="yuv420p10le", color_transfer="smpte2084")
        cmd = A.build_command(job, CFG, OUT)
        self.assertEqual(cmd[cmd.index("-profile:v") + 1], "1")


class CliTest(unittest.TestCase):
    def test_missing_ffmpeg_returns_2(self):
        """没装 ffmpeg 时 CLI 要给可判读的结果，不能摊成 NoneType 异常"""
        saved = A.FFMPEG
        A.FFMPEG = None
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = A.run_cli([os.path.join("sample", "a.png"), "-p", "image"])
        finally:
            A.FFMPEG = saved
        self.assertEqual(rc, 2)
        self.assertIn("ffmpeg", buf.getvalue())

    def test_missing_ffmpeg_error_carries_download_url(self):
        """报错里要给出下载落点，否则用户只知道缺东西、不知道怎么补"""
        self.assertIn(A.FFMPEG_DOWNLOAD_URL, A.ffmpeg_missing_text())
        self.assertTrue(A.FFMPEG_DOWNLOAD_URL.startswith("https://"))

    def test_missing_ffmpeg_text_lists_all_three_ways(self):
        """三种放法都要提到，别只写一种"""
        t = A.ffmpeg_missing_text()
        self.assertIn("tools", t)
        self.assertIn("FFMPEG_PATH", t)
        self.assertIn("PATH", t)
        self.assertIn("full", t)      # 得说清下 full 版，essentials 缺编码器

    def test_prompt_declined_does_not_open_browser(self):
        """点「否」只退出、不跳转；弹窗失败也不能把程序带崩"""
        asked, opened = [], []

        class FakeBox:
            @staticmethod
            def askyesno(title, msg):
                asked.append(msg)
                return False

        class FakeBrowser:
            @staticmethod
            def open(url):
                opened.append(url)

        with mock.patch.object(A, "messagebox", FakeBox), \
                mock.patch.object(A, "webbrowser", FakeBrowser):
            rc = A.prompt_missing_ffmpeg()
        self.assertEqual(rc, 2)
        self.assertEqual(len(asked), 1)
        self.assertIn(A.FFMPEG_DOWNLOAD_URL, asked[0])
        self.assertEqual(opened, [])

    def test_prompt_accepted_opens_download_page(self):
        opened = []

        class FakeBox:
            @staticmethod
            def askyesno(title, msg):
                return True

        class FakeBrowser:
            @staticmethod
            def open(url):
                opened.append(url)

        with mock.patch.object(A, "messagebox", FakeBox), \
                mock.patch.object(A, "webbrowser", FakeBrowser):
            rc = A.prompt_missing_ffmpeg()
        self.assertEqual(rc, 2)
        self.assertEqual(opened, [A.FFMPEG_DOWNLOAD_URL])

    def test_prompt_survives_headless(self):
        """没有图形界面时（askyesno 抛异常）只能静默返回，不能崩"""
        class BoomBox:
            @staticmethod
            def askyesno(title, msg):
                raise RuntimeError("no display")

        with mock.patch.object(A, "messagebox", BoomBox):
            self.assertEqual(A.prompt_missing_ffmpeg(), 2)


class AbitrateValidationTest(unittest.TestCase):
    def test_arg_out_of_range_rejected(self):
        """CLI 传 999 必须当场报错，而不是交给 ffmpeg 自己截断"""
        import argparse
        with self.assertRaises(argparse.ArgumentTypeError):
            A.abitrate_arg("999")
        with self.assertRaises(argparse.ArgumentTypeError):
            A.abitrate_arg("0")
        with self.assertRaises(argparse.ArgumentTypeError):
            A.abitrate_arg("128.5")

    def test_arg_in_range_passes(self):
        self.assertEqual(A.abitrate_arg("160"), 160)
        self.assertEqual(A.abitrate_arg("32"), 32)

    def test_cfg_value_clamped(self):
        """配置里被手改成 999（改 config.json）也不能原样落进命令"""
        self.assertEqual(A.clamp_abitrate(999), A.AUDIO_BITRATE_RANGE[1])
        self.assertEqual(A.clamp_abitrate(1), A.AUDIO_BITRATE_RANGE[0])
        self.assertEqual(A.clamp_abitrate("abc"), 160)
        cmd = A.build_command(JOB_V, dict(CFG, video_abitrate=999), OUT)
        self.assertEqual(cmd[cmd.index("-b:a") + 1], f"{A.AUDIO_BITRATE_RANGE[1]}k")


class PresetResolveTest(unittest.TestCase):
    def test_image_file_forces_image_preset(self):
        self.assertEqual(A.resolve_preset("image", "movie"), ("image", True))
        self.assertEqual(A.resolve_preset("image", "image"), ("image", False))

    def test_audio_file_forces_audio_preset(self):
        self.assertEqual(A.resolve_preset("audio", "compat"), ("audio", True))

    def test_video_file_rejects_audio_and_image_presets(self):
        self.assertEqual(A.resolve_preset("video", "image"), ("movie", True))
        self.assertEqual(A.resolve_preset("video", "compat"), ("compat", False))


class ImageResizeTest(unittest.TestCase):
    JOB_I = {"path": "a.png", "kind": "image", "preset": "image", "ext_out": ".webp"}

    def test_image_scaled_when_limit_set(self):
        """「限制分辨率」对图片也必须生效（v1.2 之前这里是死开关）"""
        cmd = A.build_command(dict(self.JOB_I), dict(CFG, resolution="1080p"), "o.webp")
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("min(1080,iw)", vf)
        self.assertIn("force_original_aspect_ratio=decrease", vf)

    def test_image_untouched_at_original(self):
        cmd = A.build_command(dict(self.JOB_I), dict(CFG, resolution="原始"), "o.webp")
        self.assertNotIn("-vf", cmd)

    def test_video_limit_still_works(self):
        cmd = A.build_command(dict(JOB_V), dict(CFG, resolution="720p"), OUT)
        self.assertIn("min(720,ih)", cmd[cmd.index("-vf") + 1])


class TonemapCurveTest(unittest.TestCase):
    HDR = dict(JOB_V, pix_fmt="yuv420p10le", color_transfer="smpte2084",
               color_primaries="bt2020", max_cll=1000)

    def vf_of(self, cfg):
        cmd = A.build_command(self.HDR, cfg, OUT)
        return cmd[cmd.index("-vf") + 1]

    def test_default_curve_is_hable_without_desat(self):
        self.assertIn("tonemap=hable:desat=0", self.vf_of(CFG))

    def test_other_curves_pass_through(self):
        for curve in ("mobius", "reinhard", "clip"):
            vf = self.vf_of(dict(CFG, tonemap_curve=curve))
            self.assertIn(f"tonemap={curve}", vf)
            self.assertNotIn("desat=0", vf)

    def test_unknown_curve_falls_back_to_hable(self):
        self.assertIn("tonemap=hable", self.vf_of(dict(CFG, tonemap_curve="nope")))

    def test_npl_auto_uses_probe(self):
        self.assertIn("npl=1000", self.vf_of(dict(CFG, tonemap_npl="auto")))
        # 探测拿不到最大亮度时退回 100
        job = dict(self.HDR, max_cll=0)
        cmd = A.build_command(job, dict(CFG, tonemap_npl="auto"), OUT)
        self.assertIn("npl=100", cmd[cmd.index("-vf") + 1])

    def test_npl_clamped(self):
        self.assertIn("npl=100", self.vf_of(dict(CFG, tonemap_npl=10)))


if __name__ == "__main__":
    unittest.main()