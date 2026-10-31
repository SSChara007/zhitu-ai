# -*- coding: utf-8 -*-
"""tools/workplan.py 的单元测试。

只测纯逻辑：解析、判定、渲染。跑测试、读 git 这类会碰真实仓库的动作不在这里测，
它们有 `--no-tests` 与独立的人工验证入口。
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools import workplan as wp  # noqa: E402


def _make_tree(files: dict) -> Path:
    """在临时目录里铺一套文件，返回根目录。"""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    # 让临时目录活到测试结束
    _make_tree._tmp = getattr(_make_tree, "_tmp", [])
    _make_tree._tmp.append(tmp)
    return root


class TestVersionParsing(unittest.TestCase):
    def test_parse_app_version(self):
        root = _make_tree({"config.py": 'APP_VERSION = "3.1.2"\n'})
        self.assertEqual(wp.parse_app_version(root), "3.1.2")

    def test_parse_readme_badge(self):
        root = _make_tree(
            {"README.md": "![v](https://img.shields.io/badge/version-3.1.2-blue.svg)\n"}
        )
        self.assertEqual(wp.parse_readme_version(root), "3.1.2")

    def test_consistency_flags_mismatch(self):
        root = _make_tree(
            {
                "config.py": 'APP_VERSION = "3.0.0"\n',
                "README.md": "badge/version-2.9.0-blue\n",
                "templates/base.html": "v2.1.0925\n",
            }
        )
        result = wp.check_version(root)
        self.assertFalse(result["consistent"])
        self.assertEqual(result["app"], "3.0.0")
        self.assertEqual(result["readme"], "2.9.0")
        self.assertFalse(result["footer_ok"])

    def test_consistency_ok(self):
        root = _make_tree(
            {
                "config.py": 'APP_VERSION = "3.0.0"\n',
                "README.md": "badge/version-3.0.0-blue\n",
                "templates/base.html": "<span>v{{ app_version }}</span>\n",
            }
        )
        self.assertTrue(wp.check_version(root)["consistent"])


class TestChecklistParsing(unittest.TestCase):
    def test_release_items_keep_section_and_state(self):
        root = _make_tree(
            {
                "docs/RELEASE.md": (
                    "# 发布清单\n\n"
                    "## 一、版本与代码\n\n"
                    "- [x] 版本号已改\n"
                    "- [ ] 工作区干净\n\n"
                    "## 五、合规与许可\n\n"
                    "- [ ] 扫不到 API Key\n"
                )
            }
        )
        items = wp.release_items(root)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["section"], "一")
        self.assertTrue(items[0]["checked"])
        self.assertFalse(items[1]["checked"])
        self.assertEqual(items[2]["section"], "五")
        self.assertIn("API Key", items[2]["text"])

    def test_handoff_next_items(self):
        root = _make_tree(
            {
                "docs/HANDOFF.md": (
                    "## 六、已实现\n\n1. 不该被收进来\n\n"
                    "## 七、下一步候选（按价值排序）\n\n"
                    "1. **重拍首页截图**：横幅文案不一致\n"
                    "2. 补一张动图\n\n"
                    "## 八、发布怎么发\n\n1. 也不该被收进来\n"
                )
            }
        )
        items = wp.handoff_next_items(root)
        self.assertEqual(items, ["重拍首页截图：横幅文案不一致", "补一张动图"])


class TestScanning(unittest.TestCase):
    def test_secret_scan_finds_key(self):
        # 运行时拼出形如 Key 的字符串：写在字面量里会被本工具自己扫成"泄漏"
        fake_key = "sk-" + "0123456789abcdef" * 2
        root = _make_tree(
            {
                "a.py": f"KEY = '{fake_key}'\n",
                "b.py": "print('clean')\n",
            }
        )
        hits = wp.scan_secrets(root)
        self.assertEqual(len(hits), 1)
        self.assertIn("a.py:1", hits[0])

    def test_artifact_leaks(self):
        root = _make_tree({"app.py": "x = 1\n"})
        self.assertEqual(wp.artifact_leaks(root), [])

        (root / "dist").mkdir()
        (root / "bundle.zip").write_text("x", encoding="utf-8")
        leaks = wp.artifact_leaks(root)
        self.assertEqual(sorted(leaks), ["bundle.zip", "dist"])

    def test_todo_scan_skips_docs(self):
        root = _make_tree(
            {
                "services/x.py": "# TODO: 改成异步\n",
                "docs/notes.md": "TODO 不应出现在工单里\n",
            }
        )
        todos = wp.find_todos(root)
        self.assertEqual(len(todos), 1)
        self.assertEqual(todos[0][0], "services/x.py")

    def test_todo_requires_comment_marker(self):
        """只在注释里算待办；字符串/文档里"提到 TODO"不算。"""
        root = _make_tree(
            {
                "a.py": "# TODO: 真的待办\n",
                "b.py": 'msg = "TODO 只是字符串"\n',
                "c.html": "<!-- FIXME: 模板待办 -->\n",
                "d.js": "// XXX: 这里要改\n",
            }
        )
        todos = wp.find_todos(root)
        paths = sorted(p for p, _, _ in todos)
        self.assertEqual(paths, ["a.py", "c.html", "d.js"])


class TestActions(unittest.TestCase):
    def _health(self, **overrides):
        base = {
            "tests": {"ok": True, "ran": 93, "failed": 0, "seconds": 0.9, "error": ""},
            "version": {"app": "3.0.0", "readme": "3.0.0", "footer_ok": True, "consistent": True},
            "secrets": [],
            "leaks": [],
            "todos": [],
            "git": {"branch": "main", "head": "abc1234", "dirty": 0, "untracked": 0},
            "size_mb": 9.3,
        }
        base.update(overrides)
        return base

    def test_failing_tests_become_p0(self):
        health = self._health(
            tests={"ok": False, "ran": 93, "failed": 2, "seconds": 1.0, "error": "FAILED (errors=2)"}
        )
        actions = wp.build_actions(health, [], [])
        self.assertEqual(actions[0]["priority"], "P0")
        self.assertIn("2", actions[0]["action"])
        self.assertEqual(actions[0]["id"], "T-1")

    def test_clean_repo_produces_no_p0(self):
        actions = wp.build_actions(self._health(), [], [])
        self.assertFalse([a for a in actions if a["priority"] == "P0"])

    def test_release_p0_items_are_capped(self):
        # 用五条互不相似的合规项（相似会被 dedupe 合并，那是另一条测试的事）
        texts = [
            "扫不到硬编码的 API Key",
            "LICENSE 与第三方声明跟依赖版本对得上",
            "隐私表述复核：本地优先但非离线",
            "页面免责提示仍在",
            "示例数据不含真实个人信息",
            "导出文件的免责声明仍然存在",
        ]
        release = [{"section": "五", "checked": False, "text": t} for t in texts]
        actions = wp.build_actions(self._health(), release, [])
        p0 = [a for a in actions if a["priority"] == "P0"]
        self.assertEqual(len(p0), 4)


class TestConvergence(unittest.TestCase):
    """工单不能只是照抄清单：要会去重、要会在临近截止时换优先级。"""

    def test_dedupe_merges_same_intent(self):
        actions = [
            {"priority": "P1", "action": "重拍首页截图：home.png 顶部横幅文案过期，待重拍", "target": "docs/HANDOFF.md", "verify": "v", "status": "s"},
            {"priority": "P0", "action": "6 张截图与当前界面一致——home.png 顶部横幅文案过期，待重拍", "target": "docs/RELEASE.md", "verify": "v", "status": "s"},
        ]
        kept = wp.dedupe(actions)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["priority"], "P0", "应保留优先级更高的那条")

    def test_dedupe_keeps_different_items(self):
        actions = [
            {"priority": "P0", "action": "补一张面试追问的动图", "target": "a", "verify": "v", "status": "s"},
            {"priority": "P0", "action": "核对 LICENSE 与依赖版本", "target": "b", "verify": "v", "status": "s"},
        ]
        self.assertEqual(len(wp.dedupe(actions)), 2)

    def test_deadline_demotes_release_promotes_demo(self):
        actions = [
            {"priority": "P0", "action": "git tag v3.0.0", "target": "r", "verify": "v", "status": "s"},
            {"priority": "P2", "action": "彩排一遍演示主流程", "target": "d", "verify": "v", "status": "s"},
        ]
        out = wp.apply_deadline(actions, days_left=3)
        self.assertEqual(out[0]["priority"], "P2")
        self.assertEqual(out[1]["priority"], "P0")

    def test_deadline_ignored_when_far(self):
        actions = [{"priority": "P0", "action": "git tag v3.0.0", "target": "r", "verify": "v", "status": "s"}]
        out = wp.apply_deadline(actions, days_left=30)
        self.assertEqual(out[0]["priority"], "P0")

    def test_render_has_focus_section(self):
        health = {
            "tests": {"ok": True, "ran": 10, "failed": 0, "seconds": 0.1, "error": ""},
            "version": {"app": "3.0.0", "readme": "3.0.0", "footer_ok": True, "consistent": True},
            "secrets": [], "leaks": [], "todos": [],
            "git": {"branch": "main", "head": "abc", "dirty": 0, "untracked": 0},
            "size_mb": 4.0,
        }
        actions = [
            {"id": f"T-{i}", "priority": "P0", "action": f"行动{i}", "target": "x", "verify": "v", "status": "⬜ 待办"}
            for i in (1, 2, 3, 4)
        ]
        text = wp.render(health, actions, days_left=5)
        self.assertIn("## 今日聚焦", text)
        self.assertIn("距离截止还有 5 天", text)


class TestRender(unittest.TestCase):
    def test_render_has_health_table_and_actions(self):
        health = {
            "tests": {"ok": True, "ran": 102, "failed": 0, "seconds": 1.2, "error": ""},
            "version": {"app": "3.0.0", "readme": "3.0.0", "footer_ok": True, "consistent": True},
            "secrets": [],
            "leaks": [],
            "todos": [],
            "git": {"branch": "main", "head": "abc1234", "dirty": 0, "untracked": 0},
            "size_mb": 9.3,
        }
        actions = [
            {"id": "T-1", "priority": "P0", "action": "修测试", "target": "tests/unit/", "verify": "全过", "status": "⬜ 待办"}
        ]
        text = wp.render(health, actions)
        self.assertIn("## 健康度", text)
        self.assertIn("102/102 通过", text)
        self.assertIn("| # | 优先级 | 行动 | 落点文件 | 验收方式 | 状态 |", text)
        self.assertIn("| 1 | P0 | 修测试 |", text)

    def test_render_without_actions_says_so(self):
        health = {
            "tests": {"ok": True, "ran": 0, "failed": 0, "seconds": 0.0, "error": "skipped"},
            "version": {"app": "", "readme": "", "footer_ok": False, "consistent": False},
            "secrets": [],
            "leaks": [],
            "todos": [],
            "git": {"branch": "main", "head": "abc1234", "dirty": 0, "untracked": 0},
            "size_mb": 1.0,
        }
        text = wp.render(health, [])
        self.assertIn("今天没有必须做的事", text)


if __name__ == "__main__":
    unittest.main()
