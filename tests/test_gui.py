# -*- coding: utf-8 -*-
"""GUI 层用例：拖放解析、队列增删、启动/停止、关窗收尾。

这些行为以前只能手点，回归全靠人。这里用真控件跑（不真显示窗口），
建不出窗口的环境（无显示 / Tcl 缺失）整体 skip，避免环境问题把 CI 判红。

注意两点，否则用例自己会踩坑：
  1. `HAS_DND` 是模块级常量，普通 tk.Tk() 没有拖放方法 —— 建 App 前要压成 False；
  2. `CFG_PATH` 指向程序目录，跑测试会读写仓库里的 config.json —— 换到临时目录。
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "app"))

import tkinter as tk  # noqa: E402

import app as A  # noqa: E402


class FakeProc:
    """假的 ffmpeg 进程：只记调用，不真起子进程。"""

    def __init__(self, alive=True):
        self.killed = False
        self.waited = None
        self._alive = alive

    def poll(self):
        return None if self._alive else 0

    def kill(self):
        self.killed = True
        self._alive = False

    def wait(self, timeout=None):
        self.waited = timeout
        return 0


class GuiTestBase(unittest.TestCase):
    """每个用例一套干净窗口 + 临时配置目录。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ms_gui_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg_backup = A.CFG_PATH
        A.CFG_PATH = os.path.join(self.tmp, "config.json")
        self.addCleanup(lambda: setattr(A, "CFG_PATH", self.cfg_backup))
        self.dnd_backup = A.HAS_DND
        A.HAS_DND = False                      # 普通 Tk 没有 drag&drop 方法
        self.addCleanup(lambda: setattr(A, "HAS_DND", self.dnd_backup))
        try:
            self.root = tk.Tk()
        except Exception as e:                 # 无显示 / 无 Tcl：整类跳过
            raise unittest.SkipTest(f"建不出窗口，跳过 GUI 用例：{e}")
        self.root.withdraw()                   # 不真弹窗
        # 探测会起 ffprobe，这里压掉，用例只关心队列本身
        patcher = mock.patch.object(A, "probe", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = A.App(self.root)

    def tearDown(self):
        # 只放掉图标引用就够；连 StringVar 一起清会触发
        # Tcl_AsyncDelete: async handler deleted by the wrong thread 直接崩进程
        try:
            self.app._icon = None
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    # ---------- 小工具
    def touch(self, name, folder=None):
        p = os.path.join(folder or self.tmp, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"x")
        return p

    def rows(self):
        return self.root.tk.splitlist(self.app.tree.get_children())

    def assert_window_gone(self):
        """窗口销毁后 winfo_exists 会抛 TclError，两种结果都算关掉了"""
        try:
            self.assertFalse(self.root.winfo_exists())
        except tk.TclError:
            pass


class DropTest(GuiTestBase):
    def test_drop_unquotes_paths_with_spaces(self):
        """拖进来的每个路径都是 {C:\\a b.mp4} 这种形态，不能带花括号入库

        tkdnd 给每一项都套花括号；不套的话 Tcl 会把 \\t、\\a 当转义吃掉（实测 C:\\t\\c.mkv
        变成 C:<TAB>c.mkv），所以这里按真实数据造，别用裸路径拼。
        """
        p1 = self.touch("a b.mp4")
        p2 = self.touch("c.mkv")
        self.app.on_drop(mock.Mock(data="{%s} {%s}" % (p1, p2)))
        self.assertEqual([j["path"] for j in self.app.jobs], [p1, p2])

    def test_braces_are_stripped_by_add_paths_too(self):
        p = self.touch("d e.mp4")
        self.app.add_paths(["{%s}" % p])
        self.assertEqual(self.app.jobs[0]["path"], p)


class AddPathsTest(GuiTestBase):
    def test_same_file_added_twice_keeps_one_row(self):
        p = self.touch("dup.mp4")
        self.app.add_paths([p])
        self.app.add_paths([p])
        self.assertEqual(len(self.app.jobs), 1)
        self.assertEqual(len(self.rows()), 1)

    def test_unknown_extension_is_ignored_with_hint(self):
        p = self.touch("notes.txt")
        self.app.add_paths([p])
        self.assertEqual(self.app.jobs, [])
        self.assertIn("没有可识别", self.app.lbl_hint.cget("text"))

    def test_folder_scans_first_level_only(self):
        """拖文件夹只扫第一层，深层目录不递归（避免一不小心加进几百个文件）"""
        self.touch("top.mp4")
        self.touch("deep.mp4", folder=os.path.join(self.tmp, "sub"))
        self.touch("readme.txt")
        self.app.add_paths([self.tmp])
        self.assertEqual([os.path.basename(j["path"]) for j in self.app.jobs], ["top.mp4"])

    def test_kind_and_size_are_recorded(self):
        p = self.touch("m.mp4")
        self.app.add_paths([p])
        job = self.app.jobs[0]
        self.assertEqual(job["kind"], "video")
        self.assertEqual(job["size"], 1)
        # 探测在后台线程补，这里状态可能是「探测中」也可能已经被置成「等待」
        self.assertIn(job["status"], ("探测中", "等待"))


class RemoveTest(GuiTestBase):
    def test_remove_when_idle_drops_job_and_row(self):
        p1, p2 = self.touch("a.mp4"), self.touch("b.mp4")
        self.app.add_paths([p1, p2])
        self.app.tree.selection_set(self.rows()[0])
        self.app.remove_selected()
        self.assertEqual([j["path"] for j in self.app.jobs], [p2])
        self.assertEqual(len(self.rows()), 1)

    def test_remove_while_running_only_marks(self):
        """运行中只打标记：本轮快照已经捕获了任务，行删了还是会压"""
        p1, p2 = self.touch("a.mp4"), self.touch("b.mp4")
        self.app.add_paths([p1, p2])
        self.app.worker = object()
        self.app.tree.selection_set(self.rows()[0])
        self.app.remove_selected()
        self.assertEqual(len(self.app.jobs), 2)
        self.assertTrue(any(j.get("removed") for j in self.app.jobs))
        self.assertEqual(len(self.rows()), 1)

    def test_clear_is_blocked_while_running(self):
        self.app.add_paths([self.touch("a.mp4"), self.touch("b.mp4")])
        self.app.worker = object()
        self.app.clear_jobs()
        self.assertEqual(len(self.app.jobs), 2)
        self.app.worker = None
        self.app.clear_jobs()
        self.assertEqual(self.app.jobs, [])
        self.assertEqual(len(self.rows()), 0)


class RunControlTest(GuiTestBase):
    def test_start_without_jobs_only_informs(self):
        with mock.patch.object(A, "messagebox") as box:
            self.app.start()
        box.showinfo.assert_called_once()
        self.assertIsNone(self.app.worker)

    def test_start_without_ffmpeg_prompts_and_does_not_spawn_worker(self):
        self.app.add_paths([self.touch("a.mp4")])
        self.app.jobs[0]["status"] = "等待"
        saved = A.FFMPEG
        A.FFMPEG = None
        try:
            with mock.patch.object(A, "prompt_missing_ffmpeg") as prompt:
                self.app.start()
        finally:
            A.FFMPEG = saved
        prompt.assert_called_once()
        self.assertIsNone(self.app.worker)

    def test_stop_sets_flag_and_kills_current(self):
        proc = FakeProc()
        self.app.current = {"proc": proc}
        self.app.stop()
        self.assertTrue(self.app.cancel_flag)
        self.assertTrue(proc.killed)
        self.assertIn("停止", self.app.lbl_prog.cget("text"))

    def test_stop_tolerates_job_without_proc(self):
        self.app.current = {}
        self.app.stop()            # 不该抛
        self.assertTrue(self.app.cancel_flag)


class CloseTest(GuiTestBase):
    def test_close_kills_proc_and_deletes_partial_output(self):
        """关窗必须收尾：杀掉 ffmpeg、删掉半成品，别留孤儿进程继续烧 CPU"""
        partial = self.touch("half_min.mp4")
        proc = FakeProc()
        self.app.worker = object()
        self.app.current = {"proc": proc, "out_target": partial}
        self.app.on_close()
        self.assertTrue(proc.killed)
        self.assertEqual(proc.waited, 5)
        self.assertFalse(os.path.exists(partial))

    def test_close_when_idle_still_destroys_window(self):
        self.app.on_close()
        self.assert_window_gone()

    def test_close_survives_proc_without_poll(self):
        """进程对象残缺（已退出 / 被别的路径清掉）时关窗也不能卡住"""
        self.app.worker = object()
        self.app.current = {"proc": None, "out_target": None}
        self.app.on_close()
        self.assert_window_gone()


class OutPathTest(GuiTestBase):
    def job(self, name, kind="video"):
        return {"path": os.path.join(self.tmp, name), "kind": kind}

    def test_video_default_extension(self):
        out = self.app.out_path_for(self.job("a.mp4"))
        self.assertTrue(out.endswith("a_min.mp4"))

    def test_subs_switch_to_mkv(self):
        self.app.cfg["subs"] = True
        self.assertTrue(self.app.out_path_for(self.job("a.mp4")).endswith("a_min.mkv"))

    def test_image_format_drives_extension(self):
        self.app.cfg["image_fmt"] = "jpg"
        self.assertTrue(self.app.out_path_for(self.job("a.png", "image")).endswith("a_min.jpeg"))
        self.app.cfg["image_fmt"] = "webp"
        self.assertTrue(self.app.out_path_for(self.job("a.png", "image")).endswith("a_min.webp"))

    def test_audio_format_drives_extension(self):
        self.app.cfg["audio_fmt"] = "aac"
        self.assertTrue(self.app.out_path_for(self.job("a.wav", "audio")).endswith("a_min.m4a"))
        self.app.cfg["audio_fmt"] = "mp3"
        self.assertTrue(self.app.out_path_for(self.job("a.wav", "audio")).endswith("a_min.mp3"))
        self.app.cfg["audio_fmt"] = "opus"
        self.assertTrue(self.app.out_path_for(self.job("a.wav", "audio")).endswith("a_min.opus"))

    def test_existing_output_is_not_overwritten(self):
        """默认绝不盖已有文件，退到 xxx (1).mp4"""
        old = self.touch("a_min.mp4")
        out = self.app.out_path_for(self.job("a.mp4"))
        self.assertNotEqual(out, old)
        self.assertTrue(out.endswith("a_min (1).mp4"))

    def test_overwrite_flag_keeps_same_name(self):
        old = self.touch("a_min.mp4")
        self.app.cfg["overwrite"] = True
        self.assertEqual(self.app.out_path_for(self.job("a.mp4")), old)

    def test_outdir_mode_uses_configured_folder(self):
        outdir = os.path.join(self.tmp, "out")
        self.app.cfg["outmode"] = "dir"
        self.app.cfg["outdir"] = outdir
        out = self.app.out_path_for(self.job("a.mp4"))
        self.assertEqual(os.path.dirname(out), outdir)
        self.assertTrue(os.path.isdir(outdir))


if __name__ == "__main__":
    unittest.main()