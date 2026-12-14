# -*- coding: utf-8 -*-
"""无人值守自测：走完整 GUI 队列路径（添加 → 后台探测 → 开始 → 进度 → 完成）。

用法: python selftest_queue.py <素材路径> [预设] [画质]
退出码: 0 全部完成且成品存在；1 有任务没成功；2 参数不对
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as A

try:
    from tkinterdnd2 import TkinterDnD
except Exception:          # 拖放是可选依赖，没有也能跑队列
    TkinterDnD = None

if len(sys.argv) < 2:
    print("用法: python selftest_queue.py <素材路径> [预设] [画质]")
    sys.exit(2)

clip = sys.argv[1]
preset = sys.argv[2] if len(sys.argv) > 2 else "movie"
quality = int(sys.argv[3]) if len(sys.argv) > 3 else 58

root = TkinterDnD.Tk() if TkinterDnD else A.tk.Tk()
ui = A.App(root)
ui.cbo_preset.current(list(A.PRESETS).index(preset))
ui.var_q.set(quality)
ui.refresh_quality_label()          # 滑块 → cfg 的回写就在这一步
ui.add_paths([clip])
print("queued:", len(ui.jobs), "cfg.quality:", ui.cfg["quality"])


def pump(seconds):
    t0 = time.time()
    while time.time() - t0 < seconds:
        root.update()
        time.sleep(0.02)


t0 = time.time()
while time.time() - t0 < 60 and any(j["status"] == "探测中" for j in ui.jobs):
    pump(0.1)

t0 = time.time()
ui.start()
while ui.worker and time.time() - t0 < 600:
    pump(0.1)
pump(0.5)

ok = 0
for j in ui.jobs:
    done = j["status"].startswith("完成") and bool(j.get("out")) and os.path.exists(j["out"])
    ok += 1 if done else 0
    print("RESULT", j["status"], j.get("out"), j.get("out_size"), "src", j["size"],
          "sec", round(time.time() - t0, 1), "OK" if done else "FAIL")
total = len(ui.jobs)
print(f"通过 {ok}/{total}")
root.destroy()
sys.exit(0 if total > 0 and ok == total else 1)