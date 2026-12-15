# -*- coding: utf-8 -*-
"""GUI 层用例：拖放解析、队列增删、启动/停止、关窗收尾。

这些行为以前只能手点，回归全靠人。这里用真控件跑（不真显示窗口），
建不出窗口的环境（无显示 / Tcl 缺失）整体 skip，避免环境问题把 CI 判红。

注意两点，否则用例自己会踩坑：
  1. `HAS_DND` 是模块级常量，普通 tk.Tk() 没有拖放方法 —— 建 App 前要压成 False；
  2. `CFG_PATH` 指向程序目录，跑测试会读写仓库里的 config.json —— 换到临时目录。
"""
import gc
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


_ORIG_HOOK = sys.unraisablehook


def _quiet_hook(unraisable):
    """tkinter 的 Variable/Image 在解释器销毁后才被回收时会打
    "main thread is not in main loop"，用例本身是过的，别让这些字盖住真失败。
    只吞这一句，其它 unraisable 照旧抛给默认钩子。"""
    if "main thread is not in main loop" in str(unraisable.exc_value):
        return
    _ORIG_HOOK(unraisable)


def setUpModule():
    sys.unraisablehook = _quiet_hook


def tearDownModule():
    sys.unraisablehook = _ORIG_HOOK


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
        # 顺序很重要：控件里的 command 回调持有 App，必须先拆控件再丢 App，
        # 再趁解释器活着回收一遍，能少掉大部分 tkinter 收尾噪声。
        # 注意：逐个 setattr(None) 清变量会触发 Tcl_AsyncDelete 直接把进程打崩，不能那么干。
        try:
            self.app._icon = None
        except Exception:
            pass
        try:
            for w in self.root.winfo_children():
                w.destroy()
        except Exception:
            pass
        self.app = None
        gc.collect()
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


class BadDropTest(GuiTestBase):
    def test_nonexistent_path_says_nothing_recognisable(self):
        """拖进一个不存在/不支持的路径：不能加行，也不能静默什么都不说"""
        self.app.add_paths([os.path.join(self.tmp, "ghost.mp4")])
        self.assertEqual(self.app.jobs, [])
        self.assertIn("没有可识别", self.app.lbl_hint.cget("text"))

    def test_folder_without_media_reports_same_hint(self):
        os.makedirs(os.path.join(self.tmp, "empty_dir"))
        self.touch("readme.txt", folder=os.path.join(self.tmp, "empty_dir"))
        self.app.add_paths([os.path.join(self.tmp, "empty_dir")])
        self.assertEqual(self.app.jobs, [])


class TickTest(GuiTestBase):
    """刷新循环：队列消费、进度条、按钮恢复、异常不能把循环弄死。"""

    def add_job(self, name="a.mp4", kind="video", size=1000):
        p = self.touch(name)
        self.app.add_paths([p])
        job = self.app.jobs[-1]
        job["size"] = size
        return job

    def test_row_message_updates_tree(self):
        job = self.add_job(size=1000)
        job["out"] = os.path.join(self.tmp, "a_min.mp4")
        job["out_size"] = 250
        job["status"] = "完成"
        job["meta"] = "1920x1080 · 10s"
        self.app.update_row(job)
        self.app.tick()
        vals = self.app.tree.item(job["iid"], "values")
        self.assertEqual(vals[4], "完成")
        self.assertEqual(vals[6], "75%")      # 节省 75%

    def test_done_message_restores_start_button(self):
        self.app.btn_start.state(["disabled"])
        self.app.uiq.put(("done", "全部处理完毕：完成 3"))
        self.app.tick()
        # 收尾后「开始压制」要能再点，否则用户只能重启程序
        self.assertNotIn("disabled", self.app.btn_start.state())
        self.assertEqual(self.app.lbl_prog.cget("text"), "全部处理完毕：完成 3")
        self.assertEqual(int(float(self.app.pb["value"])), 100)

    def test_done_after_cancel_keeps_progress_untouched(self):
        """手动停止时不能把进度条刷成 100%"""
        self.app.pb["value"] = 37
        self.app.cancel_flag = True
        self.app.uiq.put(("done", "已停止：完成 1，失败 0，其余未处理"))
        self.app.tick()
        self.assertEqual(int(float(self.app.pb["value"])), 37)

    def test_current_job_drives_progress_and_status(self):
        job = self.add_job(size=1000)
        job.update({"status": "编码中", "progress": 42, "speed": "3.2x", "meta": "1920x1080 · 10s"})
        self.app.current = job
        self.app.tick()
        self.assertEqual(int(float(self.app.pb["value"])), 42)
        self.assertIn("42%", self.app.lbl_prog.cget("text"))
        self.assertIn("3.2x", self.app.lbl_prog.cget("text"))
        self.assertIn("编码中 42%", self.app.tree.item(job["iid"], "values")[4])

    def test_row_for_removed_job_is_ignored(self):
        """行被「移除选中」删掉后队列里还可能有它的消息，TclError 要吞掉"""
        job = self.add_job()
        self.app.tree.delete(job["iid"])
        self.app.uiq.put(("row", job))
        self.app.tick()          # 不该抛
        self.assertEqual(self.app.jobs[0]["path"], job["path"])

    def test_broken_payload_does_not_kill_loop(self):
        """坏消息（缺字段）也不能把刷新循环弄停：after 必须照样排下一次"""
        self.app.uiq.put(("row", {"iid": "bogus"}))
        with mock.patch.object(self.app.root, "after") as after:
            with self.assertRaises(KeyError):
                self.app.tick()
            after.assert_called_once_with(300, self.app.tick)

    def test_loop_always_reschedules(self):
        with mock.patch.object(self.app.root, "after") as after:
            self.app.tick()
        after.assert_called_once_with(300, self.app.tick)


class OpenSelectedTest(GuiTestBase):
    def test_no_selection_does_nothing(self):
        with mock.patch.object(A, "messagebox") as box, \
                mock.patch.object(A.os, "startfile", create=True) as start:
            self.app.open_selected()
        box.showerror.assert_not_called()
        start.assert_not_called()

    def test_failed_job_shows_error_text(self):
        self.app.add_paths([self.touch("bad.mp4")])
        job = self.app.jobs[0]
        job["status"] = "失败"
        job["err"] = "Invalid data found when processing input"
        self.app.tree.selection_set(job["iid"])
        with mock.patch.object(A, "messagebox") as box, \
                mock.patch.object(A.os, "startfile", create=True) as start:
            self.app.open_selected()
        box.showerror.assert_called_once()
        self.assertIn("Invalid data", box.showerror.call_args[0][1])
        start.assert_not_called()

    def test_finished_job_opens_output(self):
        self.app.add_paths([self.touch("ok.mp4")])
        job = self.app.jobs[0]
        job["out"] = self.touch("ok_min.mp4")
        job["status"] = "完成"
        self.app.tree.selection_set(job["iid"])
        with mock.patch.object(A, "messagebox") as box, \
                mock.patch.object(A.os, "startfile", create=True) as start:
            self.app.open_selected()
        start.assert_called_once_with(job["out"])
        box.showerror.assert_not_called()

    def test_output_gone_does_not_launch_anything(self):
        self.app.add_paths([self.touch("gone.mp4")])
        job = self.app.jobs[0]
        job["out"] = os.path.join(self.tmp, "never_written.mp4")
        job["status"] = "完成"
        self.app.tree.selection_set(job["iid"])
        with mock.patch.object(A.os, "startfile", create=True) as start:
            self.app.open_selected()
        start.assert_not_called()


class DoneTextTest(GuiTestBase):
    def test_counts_only_what_happened(self):
        self.assertEqual(self.app.done_text(3, 0, 0), "全部处理完毕：完成 3")
        self.assertEqual(self.app.done_text(2, 1, 0), "全部处理完毕：完成 2，失败 1")
        self.assertEqual(self.app.done_text(2, 1, 4), "全部处理完毕：完成 2，失败 1，跳过 4")

    def test_cancelled_wording(self):
        self.app.cancel_flag = True
        self.assertIn("已停止", self.app.done_text(1, 0, 0))

    def test_apply_row_marks_grown_output(self):
        """压完比源还大时要显式标出来，不然用户以为工具坏了"""
        self.app.add_paths([self.touch("g.mp4")])
        job = self.app.jobs[0]
        job.update({"size": 100, "out_size": 130, "status": "完成（变大）", "meta": "-"})
        self.app.apply_row(job)
        vals = self.app.tree.item(job["iid"], "values")
        self.assertEqual(vals[4], "完成（变大）")
        self.assertEqual(vals[6], "-30%")     # (1 - 130/100) * 100，负数就是变大了


if __name__ == "__main__":
    unittest.main()