# -*- coding: utf-8 -*-
"""分数轨迹 store/trail.py + 页面写入/清空路由的单元测试。

覆盖三类风险：
- 数据收敛：脏分数、非法类型、超上限，不能把成长曲线写歪；
- 隐私边界：trail.json 只允许分数/时间/岗位，且与 history.json 互不影响；
- 主流程隔离：写轨迹失败时，诊断/面试报告仍然必须正常返回。
"""
import json
import os
import secrets
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from store import history, trail  # noqa: E402
from store.paths import history_path, trail_path  # noqa: E402

_QUESTIONS = [{"id": "q1", "category": "行为面", "q": "讲一个你独立解决的难题。"}]
_STATE = {
    "idx": 0,
    "done": True,
    "exchanges": [
        {"qid": "q1", "turns": [{"role": "user", "text": "我做了 A 方案，提升 30%"}]}
    ],
}
_REPORT = {"overall_score": 85, "summary": "不错", "per_question": []}


class TrailStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self._tmp.name})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_append_then_load_keeps_full_fields(self):
        saved = trail.append("interview", 58, "后端开发实习生")

        self.assertEqual(
            set(saved), {"id", "created_at", "kind", "score", "job_title"}
        )
        self.assertEqual(len(saved["id"]), 12)
        self.assertEqual(saved["kind"], "interview")
        self.assertEqual(saved["score"], 58)
        self.assertEqual(saved["job_title"], "后端开发实习生")
        # created_at 是可解析的 ISO 时间（本地时间）
        time.strptime(saved["created_at"], "%Y-%m-%dT%H:%M:%S")

        self.assertEqual(trail.load_all(), [saved])
        self.assertEqual(trail_path(), os.path.join(self._tmp.name, "trail.json"))
        self.assertTrue(os.path.exists(trail_path()))

        # 轨迹文件里不得出现简历相关字段/正文
        with open(trail_path(), "r", encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("resume", raw)
        self.assertNotIn("简历", raw)

    def test_score_is_coerced_to_int_in_0_100(self):
        cases = [("85", 85), (999, 100), (-3, 0), (None, 0), ("脏值", 0), (85.7, 85)]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                saved = trail.append("interview", raw)
                self.assertEqual(saved["score"], expected)
                self.assertIsInstance(saved["score"], int)

        self.assertEqual(
            [p["score"] for p in trail.load_all()], [c[1] for c in cases]
        )

    def test_invalid_kind_raises_and_writes_nothing(self):
        with self.assertRaises(ValueError):
            trail.append("resume", 90)
        self.assertEqual(trail.load_all(), [])
        self.assertFalse(os.path.exists(trail_path()))

    def test_keeps_only_latest_points(self):
        # 不真写 500 条：把上限调小，只验证「丢最旧、留最新」的裁剪逻辑。
        with mock.patch.object(trail, "MAX_POINTS", 3):
            for i in range(5):
                trail.append("interview", i)
        self.assertEqual([p["score"] for p in trail.load_all()], [2, 3, 4])

    def test_series_takes_last_of_each_day_and_sorts_ascending(self):
        times = [
            "2026-11-02T10:00:00",
            "2026-11-01T09:00:00",
            "2026-11-01T18:00:00",
            "2026-11-01T12:00:00",
            "2026-11-02T20:00:00",
        ]
        with mock.patch.object(trail.time, "strftime", side_effect=times):
            trail.append("interview", 40)
            trail.append("interview", 50)
            trail.append("interview", 70)
            trail.append("diagnosis", 60)
            trail.append("diagnosis", 65)

        self.assertEqual(
            trail.series(),
            [
                {"date": "2026-11-01", "interview": 70, "diagnosis": 60},
                {"date": "2026-11-02", "interview": 40, "diagnosis": 65},
            ],
        )

    def test_series_missing_kind_is_none_not_zero(self):
        """当天只诊断没面试时，面试一侧必须是 None——否则曲线会画成「考了 0 分」。"""
        with mock.patch.object(
            trail.time, "strftime", return_value="2026-11-03T10:00:00"
        ):
            trail.append("diagnosis", 70)
        self.assertEqual(
            trail.series(),
            [{"date": "2026-11-03", "interview": None, "diagnosis": 70}],
        )

    def test_history_and_trail_files_are_independent(self):
        trail.append("interview", 58)
        history.append_record(
            {
                "job_title": "后端开发实习生",
                "questions": ["问题"],
                "answers": ["回答"],
                "report": {"overall_score": 80},
            }
        )
        self.assertEqual(len(history.load_all()), 1)

        # 删 trail 不影响 history
        os.remove(trail_path())
        self.assertEqual(trail.load_all(), [])
        self.assertEqual(len(history.load_all()), 1)

        # 重新写 trail 后删 history，也不影响 trail
        trail.append("diagnosis", 60)
        os.remove(history_path())
        self.assertEqual(history.load_all(), [])
        self.assertEqual([p["score"] for p in trail.load_all()], [60])

    def test_corrupt_or_missing_file_returns_empty_without_raising(self):
        self.assertEqual(trail.load_all(), [])
        self.assertEqual(trail.series(), [])

        os.makedirs(os.path.dirname(trail_path()), exist_ok=True)
        with open(trail_path(), "w", encoding="utf-8") as f:
            f.write('{"这不是合法 JSON"')
        self.assertEqual(trail.load_all(), [])
        self.assertEqual(trail.series(), [])

        # 损坏文件不阻断后续追加：读失败按空轨迹处理，重新写合法文件
        saved = trail.append("diagnosis", 60)
        self.assertEqual(trail.load_all(), [saved])

    def test_delete_all_returns_removed_count(self):
        trail.append("interview", 58)
        trail.append("diagnosis", 45)
        self.assertEqual(trail.delete_all(), 2)
        self.assertEqual(trail.load_all(), [])
        self.assertEqual(trail.delete_all(), 0)

    def test_persisted_json_is_a_score_array_without_resume_text(self):
        trail.append("interview", 58, "后端开发实习生")
        with open(trail_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertIsInstance(data, list)
        self.assertEqual(set(data[0]), {"id", "created_at", "kind", "score", "job_title"})
        self.assertNotIn("resume", json.dumps(data, ensure_ascii=False))


class TrailRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as app_module

        cls.app_module = app_module
        cls.app = app_module.app
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self._tmp.name})
        self._env.start()
        self.app_module._SESSIONS.clear()
        self.client = self.app.test_client()
        with self.client.session_transaction() as s:
            s["sid"] = "t" + secrets.token_hex(4)

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def _seed(self, **values):
        with self.client.session_transaction() as s:
            sid = s["sid"]
        data = self.app_module._SESSIONS.setdefault(
            sid, self.app_module._new_session()
        )["data"]
        data.update(values)

    def test_clear_route_empties_trail_and_redirects(self):
        trail.append("interview", 58)
        trail.append("diagnosis", 45)

        r = self.client.post("/trail/clear")

        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/interview/history"))
        self.assertEqual(trail.load_all(), [])

    def test_history_page_lists_scores_and_empty_hint(self):
        trail.append("interview", 58, "后端开发实习生")
        html = self.client.get("/interview/history").get_data(as_text=True)
        self.assertIn("分数轨迹", html)
        self.assertIn("只记录分数与时间，不含简历内容；可随时清空", html)
        self.assertIn("58", html)
        self.assertIn("面试", html)
        self.assertNotIn("还没有分数记录。", html)

        r = self.client.post("/trail/clear")
        self.assertEqual(r.status_code, 302)
        html = self.client.get("/interview/history").get_data(as_text=True)
        self.assertIn("还没有分数记录。完成一次诊断或面试后会开始累积。", html)

    def test_submit_appends_interview_score_and_jd_first_line(self):
        self._seed(
            questions=_QUESTIONS,
            interview_state=_STATE,
            jd="后端开发实习生\n职责：负责订单系统接口开发\n要求：熟悉 Python",
        )
        with mock.patch(
            "services.interview.evaluate_answers", return_value=_REPORT
        ), mock.patch("store.trail.append", return_value={}) as append:
            r = self.client.post("/interview/submit")

        self.assertEqual(r.status_code, 200)
        append.assert_called_once_with("interview", 85, "后端开发实习生")

    def test_diagnosis_appends_its_score(self):
        self._seed(resume_plain="张三 计算机 本科")
        diagnosis = {"score": 68, "summary": "有待提升", "issues": []}
        with mock.patch(
            "services.diagnosis.diagnose", return_value=diagnosis
        ), mock.patch("store.trail.append", return_value={}) as append:
            r = self.client.get("/resume/diagnosis")

        self.assertEqual(r.status_code, 200)
        append.assert_called_once_with("diagnosis", 68, "")

    def test_submit_still_renders_report_when_trail_write_fails(self):
        """写轨迹只是统计旁路：磁盘异常绝不能把报告页变成 500。"""
        self._seed(
            questions=_QUESTIONS,
            interview_state=_STATE,
            jd="后端开发实习生\n职责：接口开发",
        )
        with mock.patch(
            "services.interview.evaluate_answers", return_value=_REPORT
        ), mock.patch("store.trail.append", side_effect=OSError("disk gone")):
            r = self.client.post("/interview/submit")

        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("不错", html)
        self.assertIn("score-ring", html)
        # 报告仍然写回了会话，后续回溯/保存都正常
        self.assertEqual(self._data().get("report"), _REPORT)

    def _data(self):
        with self.client.session_transaction() as s:
            sid = s["sid"]
        return self.app_module._SESSIONS[sid]["data"]


if __name__ == "__main__":
    unittest.main()
