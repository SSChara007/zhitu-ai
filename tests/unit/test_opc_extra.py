# -*- coding: utf-8 -*-
"""开发者端新增四块的集成测试：流水线拓扑 / 任务看板 / 报告浏览 / 知识库预演。

为什么用真实 Flask 路由 + 真实临时文件：
- 这四个面板的价值全在「接的是不是当前系统真实产生的数据」。只测纯函数
  会漏掉路由没读对目录、模板没渲染出数字这类问题。
- 每个用例都构造「真有数据」的场景（真写 runlog、真建任务、真放 md、真读 KB），
  空状态另测；不用 mock 数据源。

隔离方式：
- ZT_DATA_DIR / ZT_OPC_REPORTS_DIR 指向临时目录；
- config.resource_path 在用例内改到临时 knowledge_base；
- config.DEV_MODE 在用例内打开（路由注册是 import 期的事，这里补注册）。
dev 关闭时 404 用子进程验证：DEV_MODE 是 import 期常量，同一解释器里改不了。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import app as app_module  # noqa: E402
import config  # noqa: E402
import thinking  # noqa: E402
import web.opc  # noqa: E402
from services import kb_admin  # noqa: E402
from services import runlog  # noqa: E402


def _ensure_dev_routes():
    """正常跑测试时 app 可能是在 DEV_MODE=0 下 import 的。

    路由注册发生在 import 期，这里补一次；已有就不重复注册（Flask 不允许
    同一 endpoint 注册两次）。
    """
    if "dev_flow_home" not in app_module.app.view_functions:
        web.opc.register(app_module.app, deps=app_module._APP_DEPS)


_SEED_PITFALLS = {
    "version": "1.0",
    "description": "test",
    "pitfalls": [
        {
            "id": "no_quant",
            "title": "缺少量化",
            "keywords": ["负责", "参与"],
            "advice": "补充数字",
        }
    ],
}


# 在模块 import 期补注册，而不是 setUpClass：unittest discover 会先把所有
# 测试模块 import 完再开始执行用例，此刻 app 还没处理过第一个请求；Flask 一旦
# 处理过请求就禁止再加路由（setup finished），放到 setUpClass 就晚了。
_ensure_dev_routes()


class OpcExtraTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="zhitu_opc_extra_")
        self.kb_root = os.path.join(self.tmp, "resource_root")
        os.makedirs(os.path.join(self.kb_root, "knowledge_base"))
        self.reports = os.path.join(self.tmp, "opc_reports")
        os.makedirs(self.reports)
        self._write_pitfalls(_SEED_PITFALLS)

        self._env = mock.patch.dict(
            os.environ,
            {"ZT_DATA_DIR": self.tmp, "ZT_OPC_REPORTS_DIR": self.reports},
            clear=False,
        )
        self._env.start()
        # 开发者端路由只在 dev 模式下存在；备份也只在 dev 模式下写。
        self._dev = mock.patch.object(config, "DEV_MODE", True)
        self._dev.start()
        # 只改知识库的文件定位，不动 Flask 已注册的模板/静态目录。
        self._rp = mock.patch.object(
            config, "resource_path", lambda rel: os.path.join(self.kb_root, rel)
        )
        self._rp.start()

        thinking._TASKS.clear()
        self.client = app_module.app.test_client()

    def tearDown(self):
        thinking._TASKS.clear()
        self._rp.stop()
        self._dev.stop()
        self._env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- 小工具 ----------

    def _write_pitfalls(self, data: dict) -> str:
        path = os.path.join(self.kb_root, "knowledge_base", "seed_resume_pitfalls.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path

    def _write_report(self, name: str, content: str) -> str:
        path = os.path.join(self.reports, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def _html(self, path: str, **kwargs) -> str:
        resp = self.client.get(path, **kwargs)
        self.assertEqual(resp.status_code, 200, f"{path} 应可打开")
        return resp.get_data(as_text=True)

    @staticmethod
    def _read_bytes(path: str) -> bytes:
        with open(path, "rb") as f:
            return f.read()


class TestFlow(OpcExtraTestCase):
    def test_flow_shows_real_ledger_counts(self):
        # 真写三条账本：诊断成功 2 次、匹配失败 1 次。
        runlog.record("diagnose", duration_ms=100, ok=True)
        runlog.record("diagnose", duration_ms=120, ok=True)
        runlog.record("match", duration_ms=200, ok=False)

        html = self._html("/__dev/flow")
        # 数字现在各自带 data-role 标记（供前端就地更新），文本断言先去掉标签。
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html))

        self.assertIn("这条链就是产品的全部处理环节", html)
        self.assertIn("简历诊断", html)   # 账本动作中文名
        self.assertIn("岗位匹配", html)
        self.assertIn("今日 2 次", text)
        self.assertIn("平均 0.1 s", text)  # 诊断平均耗时（七列并排后用秒，保留一位小数）
        self.assertIn("今日 1 次", text)
        self.assertIn("失败 1", text)     # 匹配的失败次数
        self.assertIn("数据来自今日运行记录，3 次调用", text)
        # 上传简历不是模型调用，不能凭空显示成红/绿。
        self.assertIn("只在本机读取文件，不调用模型", html)

    def test_empty_ledger_shows_explanation_not_blank_table(self):
        path = os.path.join(self.tmp, "runlog.jsonl")
        if os.path.exists(path):
            os.remove(path)

        html = self._html("/__dev/flow")

        self.assertIn("今天还没有调用记录", html)
        self.assertIn("用一次诊断或面试", html)
        # 空账本也要能看清产品链，而不是一张空白页。
        for label in ("上传简历", "解析", "诊断", "岗位匹配", "出题", "面试评估", "简历优化"):
            self.assertIn(label, html)


class TestTasks(OpcExtraTestCase):
    def test_new_task_appears_with_action_label(self):
        task_id = thinking.new_task("diagnose")
        thinking.set_stage(task_id, 1)

        # 任务看板已并入「用户流程」页：在那一页的"正在跑的任务"一节里
        html = self._html("/__dev/flow")

        self.assertIn("正在跑的任务", html)
        self.assertIn(task_id, html, "任务 id 保留在 title 里，方便排查")
        self.assertIn("简历诊断", html)
        self.assertIn("进行中", html)

    def test_empty_board_explains_how_to_get_data(self):
        html = self._html("/__dev/flow")
        self.assertIn("现在没有正在跑的分析", html)
        self.assertIn("去发起一次诊断", html)


class TestReports(OpcExtraTestCase):
    def test_groups_workplan_and_legacy_report(self):
        self._write_report("workplan_20261101.md", "# 今天的工单\n")
        self._write_report("opc_report_20260920.md", "# 旧流水线报告\n")

        html = self._html("/__dev/reports")

        self.assertIn("每日工单", html)
        self.assertIn("历史报告", html)
        self.assertIn("workplan_20261101.md", html)
        self.assertIn("opc_report_20260920.md", html)
        self.assertIn("旧版流程留下的文件", html)
        # 分组顺序：工单在前，旧报告在后。用 <h3> 定位，避免命中顶部说明文字。
        self.assertLess(html.index("workplan_20261101.md"), html.index("<h3>历史报告</h3>"))
        self.assertLess(html.index("<h3>历史报告</h3>"), html.index("opc_report_20260920.md"))

    def test_view_reads_file_and_rejects_traversal(self):
        self._write_report("workplan_20261101.md", "# 工单原文\n\n一行字\n")

        html = self._html("/__dev/reports/workplan_20261101.md")
        self.assertIn("工单原文", html)
        self.assertIn("返回列表", html)
        # <pre> 原样渲染，不解析 Markdown。
        self.assertIn("<pre class=\"report-pre\">", html)

        # 目录外放一个哨兵文件，确认穿越请求读不到它。
        with open(os.path.join(self.tmp, "config.json"), "w", encoding="utf-8") as f:
            f.write("TOP_SECRET_CONFIG")

        for bad in ("..%2fconfig.json", "..%5cconfig.json", "..%2Fconfig.json", "config.json"):
            resp = self.client.get("/__dev/reports/" + bad)
            self.assertEqual(resp.status_code, 404, f"{bad} 应被拒绝")
            self.assertNotIn("TOP_SECRET_CONFIG", resp.get_data(as_text=True))

    def test_empty_reports_explain_next_step(self):
        html = self._html("/__dev/reports")
        self.assertIn("还没有工单", html)
        self.assertIn("只重新自查", html)
        self.assertIn("还没有历史报告", html)

    def test_reads_writable_then_packaged_and_writable_wins(self):
        """可写目录 + 打包目录都读；同名文件用可写目录的版本。

        对应打包后的真实形态：opc_reports/ 随 exe 发布（只读），新工单写在
        %USERPROFILE%\\.zhitu_ai\\opc_reports；列表必须两边都能看到。
        """
        packaged = os.path.join(self.kb_root, "opc_reports")
        os.makedirs(packaged)
        writable = self.reports  # setUp 已经建好（= tmp/opc_reports）
        with open(os.path.join(packaged, "workplan_20261102.md"), "w", encoding="utf-8") as f:
            f.write("打包里的旧版本")
        with open(os.path.join(writable, "workplan_20261102.md"), "w", encoding="utf-8") as f:
            f.write("可写目录里的新版本")
        with open(os.path.join(packaged, "opc_report_20260920.md"), "w", encoding="utf-8") as f:
            f.write("随包发布的历史报告")

        # 空字符串等价于「未设置」：恢复默认的双目录读取。
        with mock.patch.dict(os.environ, {"ZT_OPC_REPORTS_DIR": ""}, clear=False):
            html = self._html("/__dev/reports")
            self.assertEqual(html.count("workplan_20261102.md"), 2)  # 列表 + 链接
            self.assertIn("opc_report_20260920.md", html)
            # 同名只出现一次，且读的是可写目录。
            view = self._html("/__dev/reports/workplan_20261102.md")
        self.assertIn("可写目录里的新版本", view)
        self.assertNotIn("打包里的旧版本", view)

    def test_daily_rerun_writes_to_writable_dir(self):
        writable = os.path.join(self.tmp, "opc_reports")
        os.makedirs(writable, exist_ok=True)
        with mock.patch.dict(os.environ, {"ZT_OPC_REPORTS_DIR": ""}, clear=False):
            self.client.post("/__dev/daily/run")
        names = [name for name in os.listdir(writable) if name.startswith("workplan_")]
        self.assertTrue(names, "工单必须落在可写目录，而不是打包目录")


class TestKbDryrun(OpcExtraTestCase):
    def _changed_pitfalls(self) -> dict:
        data = json.loads(json.dumps(_SEED_PITFALLS, ensure_ascii=False))
        data["pitfalls"].append(
            {
                "id": "new_one",
                "title": "新增条目",
                "keywords": ["测试"],
                "advice": "这是预演新增的一条",
            }
        )
        return data

    def test_valid_change_previews_counts_and_does_not_write(self):
        path = self._write_pitfalls(_SEED_PITFALLS)
        before = self._read_bytes(path)
        changed = json.dumps(self._changed_pitfalls(), ensure_ascii=False)

        resp = self.client.post(
            "/__dev/kb/dryrun", data={"lib": "pitfalls", "json": changed}
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertIn("✅ 通过", html)
        self.assertIn("会新增 1 条", html)
        self.assertIn("修改 0 条", html)
        self.assertIn("删除 0 条", html)
        self.assertIn("确认写入", html)
        button = re.search(r"<button[^>]*>\s*确认写入\s*</button>", html, re.S)
        self.assertIsNotNone(button)
        self.assertNotIn("disabled", button.group(0), "校验通过后写入按钮应可用")

        self.assertEqual(self._read_bytes(path), before, "预演绝不能写盘")
        self.assertEqual(kb_admin.list_backups("pitfalls"), [], "预演不能产生备份")

    def test_bad_field_type_shows_errors_and_does_not_write(self):
        path = self._write_pitfalls(_SEED_PITFALLS)
        before = self._read_bytes(path)
        broken = self._changed_pitfalls()
        broken["pitfalls"][-1]["title"] = 123  # 字段类型错：应为字符串
        payload = json.dumps(broken, ensure_ascii=False)

        resp = self.client.post(
            "/__dev/kb/dryrun", data={"lib": "pitfalls", "json": payload}
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertIn("❌ 不通过", html)
        self.assertIn("应为字符串", html)
        self.assertIn("数字", html)
        self.assertIn("未写入任何文件", html)
        button = re.search(r"<button[^>]*>\s*确认写入\s*</button>", html, re.S)
        self.assertIsNotNone(button)
        self.assertIn("disabled", button.group(0), "校验不过时写入按钮必须禁用")

        self.assertEqual(self._read_bytes(path), before, "校验失败绝不能写盘")
        self.assertEqual(kb_admin.list_backups("pitfalls"), [])

    def test_confirm_commit_writes_and_backs_up(self):
        path = self._write_pitfalls(_SEED_PITFALLS)
        changed = json.dumps(self._changed_pitfalls(), ensure_ascii=False)

        resp = self.client.post(
            "/__dev/kb/dryrun/commit",
            data={"lib": "pitfalls", "json": changed},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("已写入", html)
        self.assertIn("new_one", html)

        written = json.loads(self._read_bytes(path).decode("utf-8"))
        self.assertEqual(len(written["pitfalls"]), 2)
        self.assertEqual(written["pitfalls"][-1]["id"], "new_one")
        self.assertTrue(kb_admin.list_backups("pitfalls"), "确认写入应先产生一份备份")


class TestDevOff(unittest.TestCase):
    def test_all_four_routes_are_404_and_nothing_is_written(self):
        tmp = tempfile.mkdtemp(prefix="zhitu_opc_off_")
        # 报告目录放在数据目录之外，才能用「数据目录为空」断言零写入。
        reports = tempfile.mkdtemp(prefix="zhitu_opc_off_reports_")
        try:
            code = (
                "import os, app\n"
                "c = app.app.test_client()\n"
                "for p in ('/__dev/flow', '/__dev/tasks', '/__dev/reports', '/__dev/kb/dryrun'):\n"
                "    print(c.get(p).status_code)\n"
                "print(sorted(os.listdir(os.environ['ZT_DATA_DIR'])))\n"
                "print(sorted(os.listdir(os.environ['ZT_OPC_REPORTS_DIR'])))\n"
            )
            env = os.environ.copy()
            env.pop("ZT_DEV", None)
            env["ZT_DEV"] = "0"
            env["ZT_HEADLESS"] = "1"
            env["ZT_DATA_DIR"] = tmp
            env["ZT_OPC_REPORTS_DIR"] = reports
            out = subprocess.run(
                [sys.executable, "-c", code],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            lines = [line for line in out.stdout.splitlines() if line.strip()]
            self.assertEqual(lines[:4], ["404", "404", "404", "404"])
            self.assertEqual(lines[4], "[]", "dev 关闭时数据目录不应多出文件")
            self.assertEqual(lines[5], "[]", "dev 关闭时报告目录不应多出文件")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(reports, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
