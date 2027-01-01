# -*- coding: utf-8 -*-
"""回归：打字机不能吃掉最后一个字。

真实故障：动画每帧推进 2 个字符，旧写法是

    if (i <= text.length) { textContent = text.slice(0, i); i += 2; }

先画后加，于是**奇数长度**的句子永远差最后一个字符——"…分析中…"这类提示
正好是奇数，用户看到的就是少一个字。

做法：把 base.html 的打字机函数原样抽出来，配一个同步假计时器写成临时 .js，
用 Node 跑一遍，断言任何长度最终都画完整句。
（用临时文件而不是 node -e：多行脚本走参数容易被截断。）

2027-01-01：报告页的「看示范 / 深度训练」改成真流式（SSE），假打字机 typeText 已删；
那条用例改成静态检查「逐块都拼上」，其余不变。
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "templates"

HARNESS = """
const line = { textContent: "" };
const cases = __CASES__;
const out = [];
for (const c of cases) {
  line.textContent = "";
  let done = false;
  global.setInterval = function (f) {
    let cleared = false;
    global.clearInterval = function () { cleared = true; };
    for (let g = 0; g < 500 && !cleared; g++) f();
    return 1;
  };
  __FN__(line, c, function () { done = true; });
  out.push({ len: c.length, got: line.textContent, want: c, done: done });
}
process.stdout.write(JSON.stringify(out));
"""


def _extract_function(source: str, name: str) -> str:
    start = source.index("function %s(" % name)
    brace = source.index("{", start)
    depth = 0
    for i in range(brace, len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[start:i + 1]
    raise AssertionError("没找到 %s 的结尾" % name)


class TypewriterTest(unittest.TestCase):
    def _run(self, template: str, name: str):
        node = shutil.which("node") or shutil.which("node.exe")
        if not node:
            self.skipTest("本机没有 node，跳过打字机行为测试")
        src = (TEMPLATES / template).read_text(encoding="utf-8")
        fn = _extract_function(src, name)
        texts = ["奇数字符串测试", "偶数长度字符串测试", "分析中…", "ab", "abcdefg", "12345"]
        script = (
            HARNESS
            .replace("__CASES__", json.dumps(texts, ensure_ascii=False))
            .replace("__FN__", name)
        )
        with tempfile.TemporaryDirectory(prefix="zhitu_tw_") as tmp:
            path = Path(tmp) / "probe.js"
            path.write_text(fn + script, encoding="utf-8")
            out = subprocess.run(
                [node, str(path)], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=60,
            )
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        return json.loads(out.stdout)

    def test_thinking_panel_typewriter_is_complete(self):
        for row in self._run("base.html", "typeLine"):
            self.assertEqual(row["got"], row["want"], f"长度 {row['len']} 没打完：{row['got']!r}")
            self.assertTrue(row["done"], "回调必须触发，否则队列会卡住")

    def test_report_stream_appends_every_piece(self):
        """报告页在 2027-01-01 改成真流式（SSE）：没有逐字切片了，逐块拼接天然完整。

        以前这里有 typeText 的补字回归；现在拆掉假打字机，改锁「每一块都直接拼上」——
        训练气泡拼到 textContent、示范拼进 acc 再渲染，两块都不能漏。
        """
        src = (TEMPLATES / "report.html").read_text(encoding="utf-8")
        self.assertIn("bubble.textContent += piece;", src)
        self.assertIn("acc += piece;", src)
        self.assertNotIn("typeText", src)
        self.assertNotIn("function typeText", src)


class NoOldPatternTest(unittest.TestCase):
    def test_no_legacy_loop_left(self):
        for name in ("base.html", "report.html"):
            for line in (TEMPLATES / name).read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped.startswith(("//", "*", "/*")):
                    continue
                self.assertNotIn("if (i <= text.length)", stripped,
                                 f"{name} 里还有旧的打字机写法")


if __name__ == "__main__":
    unittest.main()
