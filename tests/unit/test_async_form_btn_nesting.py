# -*- coding: utf-8 -*-
"""回归：提交按钮不一定是 form 的直接子节点。

真实故障（用户截图报的"卡在正在启动 AI 分析…"）：
上传页为了让两个按钮并排，把提交按钮包进了一个 flex 行 div；
而公共脚本里是 `form.insertBefore(panel, btn)` —— 按钮不是 form 的子节点，
这一步抛 NotFoundError，于是思考面板没插进去、fetch 也没发出去，
按钮永远停在"正在启动 AI 分析…"。

同一形状还影响 JD 页、抽取页（保存并去诊断）、问卷生成页——四处都中招。
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _async_forms() -> list[tuple[str, str]]:
    """挑出所有带 data-async="true" 的表单片段（模板名, 片段）。"""
    found = []
    for tpl in sorted((ROOT / "templates").glob("*.html")):
        text = tpl.read_text(encoding="utf-8")
        for m in re.finditer(r'<form[^>]*data-async="true"[^>]*>(.*?)</form>', text, re.S):
            found.append((tpl.name, m.group(1)))
    return found


class PanelInsertionTest(unittest.TestCase):
    def test_shared_js_does_not_assume_direct_child(self):
        """公共脚本必须处理"按钮被包在别的元素里"的情况。"""
        src = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        # form 内部有按钮行 → 插到那一行后面；没有 → 往外跳出 flex 容器
        self.assertIn("row.nextSibling", src)
        self.assertIn("anchor.nextSibling", src)
        # 只查「可执行代码」：注释里提到旧写法是正常的（解释为什么不能那样写）
        code_lines = [
            ln.strip() for ln in src.splitlines()
            if ln.strip() and not ln.strip().startswith(("//", "/*", "*", "{#"))
        ]
        self.assertFalse(
            [ln for ln in code_lines if "form.insertBefore(panel, btn)" in ln],
            "不能再用 form.insertBefore(panel, btn)：按钮不一定挂在 form 下",
        )
        self.assertIn("form.appendChild(panel)", src, "兜底：面板插不进去也要继续发请求")

    def test_some_forms_actually_nest_the_button(self):
        """确认这个坑有现实对象：至少有一处提交按钮不在 form 直接子层。"""
        nested = 0
        for name, body in _async_forms():
            # 表单体第一个开标签若不是 form 的直接子级 button，就算嵌套
            first = re.search(r"<(\w+)[^>]*>", body)
            if first and first.group(1) != "button":
                nested += 1
        self.assertGreater(nested, 0, "如果所有表单都改成直挂了，这条测试可以删，但代码别改回去")


class WatchdogStillPresentTest(unittest.TestCase):
    def test_startup_watchdog(self):
        src = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("启动超时", src)
        self.assertIn("这一步比平时久", src)


if __name__ == "__main__":
    unittest.main()
