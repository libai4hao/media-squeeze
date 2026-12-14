# -*- coding: utf-8 -*-
"""scripts/check_no_local_paths.py 的口径测试。

这个脚本是公开发布前的闸门，误报会挡住正常提交、漏报会漏掉真路径，
所以两个方向都要有断言。
"""
import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCANNER = os.path.join(ROOT, "scripts", "check_no_local_paths.py")


def load_scanner():
    spec = importlib.util.spec_from_file_location("check_no_local_paths", SCANNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class NoLocalPathsTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_scanner()
        self.tmp = tempfile.mkdtemp(prefix="ms_scan_")

    def scan(self, name, payload):
        path = os.path.join(self.tmp, name)
        mode = "wb" if isinstance(payload, bytes) else "w"
        with open(path, mode, **({} if mode == "wb" else {"encoding": "utf-8"})) as fh:
            fh.write(payload)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = self.mod.main([path])
        return code, buf.getvalue()

    def test_flags_absolute_path_in_text(self):
        code, out = self.scan("a.md", "把 D:\\dev\\ffmpeg\\bin\\ffmpeg.exe 放进 tools\\\n")
        self.assertEqual(code, 1)
        self.assertIn("本机盘符路径", out)

    def test_ignores_legit_mentions(self):
        # 省略写法、软件名、正则片段、https 链接都不是泄漏
        code, _ = self.scan("b.md",
                            "用 `...\\ShanaEncoder\\tools\\x64\\ShanaEncoder.sha`，"
                            "正则 `VMAF score:\\s*`，链接 https://github.com/x\n")
        self.assertEqual(code, 0)

    def test_flags_utf16_string_in_binary(self):
        # 打包产物里的路径可能是 UTF-16LE，只按 UTF-8 扫会漏
        payload = "C:\\Users\\li\\work\\proj\\app.py".encode("utf-16-le")
        code, out = self.scan("fake.exe", b"\x00" * 16 + payload + b"\x00" * 16)
        self.assertEqual(code, 1)
        self.assertIn("u16le", out)


if __name__ == "__main__":
    unittest.main()