# -*- coding: utf-8 -*-
"""试点数据账本：导入硬规则 + 汇总口径 + 导出隐私边界 + 路由门控。

重点验证两类风险：
- 导入：文件级/事件级去重、字段白名单、严格值校验、上限、冲突保留；
- 汇总：诊断与面试分不合并、缓存命中与 legacy 不进入分数、导出只有聚合值。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from services import pilot  # noqa: E402
from store import trail  # noqa: E402
from store.jsonfile import write_json_atomic  # noqa: E402
from store.paths import (  # noqa: E402
    pilot_events_path,
    pilot_files_path,
    trail_path,
)


def _event(event_id="e1", *, score=60, kind="interview",
           created_at="2026-11-01T10:00:00", app_version="3.0.0", **extra):
    event = {
        "event_id": event_id,
        "created_at": created_at,
        "kind": kind,
        "score": score,
        "app_version": app_version,
        "model": "deepseek-flash",
        "mode": "deep" if kind == "interview" else "",
        "question_count": 6 if kind == "interview" else None,
    }
    event.update(extra)
    return event


def _payload(source_id="friend-a", events=None):
    return json.dumps(
        {
            "source_id": source_id,
            "exported_at": "2026-11-01T22:00:00",
            "events": events if events is not None else [],
        },
        ensure_ascii=False,
    ).encode("utf-8")


def _stored_events():
    path = pilot_events_path()
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class PilotImportTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self._tmp.name})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_same_file_twice_is_file_level_duplicate_and_writes_nothing(self):
        raw = _payload(events=[_event("e1", score=50)])
        first = pilot.import_payload(raw, "a.json")
        self.assertTrue(first["ok"])
        self.assertEqual(first["added"], 1)
        events_before = Path(pilot_events_path()).read_bytes()
        registry_before = json.loads(Path(pilot_files_path()).read_text("utf-8"))

        # 文件名不同也要命中：去重依据是文件字节的 SHA-256，不是文件名。
        second = pilot.import_payload(raw, "renamed.json")
        self.assertTrue(second["duplicated_file"])
        self.assertEqual(second["added"], 0)
        self.assertEqual(Path(pilot_events_path()).read_bytes(), events_before)
        self.assertEqual(
            json.loads(Path(pilot_files_path()).read_text("utf-8")),
            registry_before,
            "重复文件不能新增台账行",
        )
        self.assertEqual(len(_stored_events()), 1)

    def test_two_sources_with_same_score_and_time_are_both_kept(self):
        when = "2026-11-01T10:00:00"
        pilot.import_payload(
            _payload("friend-a", [_event("e-a", score=60, created_at=when)])
        )
        pilot.import_payload(
            _payload("friend-b", [_event("e-b", score=60, created_at=when)])
        )

        self.assertEqual(len(_stored_events()), 2, "不同来源的同分同时间点都要保留")
        summary = pilot.summary()
        self.assertEqual(summary["events"]["total"], 2)
        self.assertEqual(summary["sources"]["imported"], 2)
        self.assertEqual(
            {row["source_id"] for row in summary["per_source"]},
            {"friend-a", "friend-b"},
        )

    def test_forbidden_field_rejects_whole_file_and_stores_no_original(self):
        bad = _event("e1", score=80)
        bad["answers"] = ["这是我的回答正文，不能被落盘"]
        raw = _payload(events=[_event("e2", score=70), bad])

        result = pilot.import_payload(raw, "secret.json")

        self.assertFalse(result["ok"])
        self.assertEqual(result["added"], 0)
        self.assertIn("answers", result["rejected"][0]["reason"])
        self.assertFalse(os.path.exists(pilot_events_path()), "整份拒绝时不能写任何事件")

        ledger_text = Path(pilot_files_path()).read_text("utf-8")
        self.assertIn(result["rejected"][0]["reason"], ledger_text)
        self.assertIn("sha256", ledger_text)
        self.assertNotIn("这是我的回答正文", ledger_text)
        self.assertNotIn("secret.json", ledger_text)

        # 被拒文件同样进台账：再次导入直接按重复文件处理，不会重新解析。
        again = pilot.import_payload(raw, "secret.json")
        self.assertTrue(again["duplicated_file"])
        self.assertFalse(os.path.exists(pilot_events_path()))

    def test_string_score_is_rejected_not_clamped(self):
        raw = _payload(
            events=[
                _event("bad", score="85"),
                _event("too-high", score=150),
                _event("good", score=90, created_at="2026-11-01T11:00:00"),
            ]
        )

        result = pilot.import_payload(raw, "scores.json")

        self.assertEqual(result["added"], 1)
        self.assertEqual(
            sum(item["count"] for item in result["rejected"]), 2,
            "字符串分数和越界分数各算一条拒绝，不能夹成 85/100",
        )
        stored = _stored_events()
        self.assertEqual([e["event_id"] for e in stored], ["good"])
        self.assertEqual(stored[0]["score"], 90)
        self.assertIsInstance(stored[0]["score"], int)

    def test_same_event_id_same_content_is_skipped_different_content_conflicts(self):
        base = _event("shared", score=50)
        first = pilot.import_payload(_payload("friend-a", [base]))
        self.assertEqual(first["added"], 1)

        same = pilot.import_payload(_payload("friend-b", [dict(base)]))
        self.assertEqual(same["duplicated_event"], 1)
        self.assertEqual(same["added"], 0)
        self.assertEqual(len(_stored_events()), 1)

        different = pilot.import_payload(
            _payload("friend-c", [_event("shared", score=70)])
        )
        self.assertEqual(different["added"], 1, "冲突不合并：新版本也要保留")
        self.assertEqual(len(different["conflicts"]), 1)
        self.assertEqual(len(_stored_events()), 2)
        self.assertEqual(
            sorted(e["score"] for e in _stored_events()), [50, 70]
        )
        self.assertEqual(pilot.summary()["conflicts"], 1)

    def test_over_event_limit_is_rejected_with_reason(self):
        raw = _payload(
            "big",
            [_event(f"{i:032x}", score=50) for i in range(pilot.MAX_EVENTS + 1)],
        )

        result = pilot.import_payload(raw, "big.json")

        self.assertFalse(result["ok"])
        self.assertIn(str(pilot.MAX_EVENTS), result["rejected"][0]["reason"])
        self.assertFalse(os.path.exists(pilot_events_path()))

    def test_over_2mb_is_rejected_with_reason(self):
        raw = b"x" * (pilot.MAX_FILE_BYTES + 1)

        result = pilot.import_payload(raw, "huge.json")

        self.assertFalse(result["ok"])
        self.assertIn("2 MB", result["rejected"][0]["reason"])
        self.assertFalse(os.path.exists(pilot_events_path()))

    def test_non_dict_event_is_skipped_but_other_events_are_kept(self):
        raw = _payload("mixed", ["not-an-object", _event("ok", score=66)])

        result = pilot.import_payload(raw, "mixed.json")

        self.assertTrue(result["ok"])
        self.assertEqual(result["added"], 1)
        self.assertEqual(result["rejected"][0]["count"], 1)
        self.assertEqual([e["event_id"] for e in _stored_events()], ["ok"])

    def test_source_id_self_is_reserved_for_local_machine(self):
        result = pilot.import_payload(
            _payload("self", [_event("e1", score=60)]), "self.json"
        )
        self.assertFalse(result["ok"])
        self.assertIn("self", result["rejected"][0]["reason"])
        self.assertFalse(os.path.exists(pilot_events_path()))


class PilotSummaryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self._tmp.name})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_cache_hit_is_excluded_from_scores_but_counted(self):
        trail.append("diagnosis", 90, cache_hit=True)
        trail.append("diagnosis", 60)
        trail.append("interview", 80)

        summary = pilot.summary()

        self.assertEqual(summary["events"]["total"], 3)
        self.assertEqual(summary["events"]["cache_hit_excluded"], 1)
        self.assertEqual(summary["excluded_total"], 1)
        self.assertEqual(
            [item["reason"] for item in summary["excluded"]],
            ["缓存命中（同一结果重复产生）"],
        )
        self.assertEqual(summary["scores"]["diagnosis"]["n"], 1)
        self.assertEqual(summary["scores"]["diagnosis"]["median"], 60)
        self.assertEqual(summary["scores"]["interview"]["n"], 1)
        self.assertEqual(summary["scores"]["interview"]["median"], 80)
        self.assertNotIn(
            90,
            [d["diagnosis"] for d in summary["by_day"]],
            "缓存命中的 90 分不能被当成一次新练习",
        )

    def test_legacy_event_is_counted_but_not_scored(self):
        # 老格式：没有 app_version / event_id / cache_hit。
        write_json_atomic(
            trail_path(),
            [
                {
                    "id": "old123",
                    "created_at": "2026-10-01T10:00:00",
                    "kind": "diagnosis",
                    "score": 95,
                    "job_title": "旧岗位",
                }
            ],
        )
        trail.append("diagnosis", 50)

        summary = pilot.summary()

        self.assertEqual(summary["events"]["total"], 2)
        self.assertEqual(summary["events"]["legacy"], 1)
        self.assertEqual(summary["scores"]["diagnosis"]["n"], 1)
        self.assertEqual(summary["scores"]["diagnosis"]["median"], 50)
        self.assertEqual(
            [item["reason"] for item in summary["excluded"]],
            ["版本未知（缺少 app_version）"],
        )
        # legacy 点不进入按天分数，也不进入任何来源的中位数。
        self.assertNotIn(95, [d["diagnosis"] for d in summary["by_day"]])
        self.assertEqual(
            summary["per_source"][0]["diagnosis_n"], 1
        )

    def test_interview_and_diagnosis_are_never_merged(self):
        for score in (40, 50, 60):
            trail.append("diagnosis", score)
        for score in (80, 90):
            trail.append("interview", score)

        summary = pilot.summary()

        self.assertEqual(summary["scores"]["diagnosis"]["n"], 3)
        self.assertEqual(summary["scores"]["diagnosis"]["median"], 50)
        self.assertEqual(summary["scores"]["interview"]["n"], 2)
        self.assertEqual(summary["scores"]["interview"]["median"], 85)
        # 没有任何把两类混在一起的字段。
        self.assertNotIn("overall", summary["scores"])
        self.assertNotIn("combined", summary["scores"])
        self.assertNotIn("all", summary["scores"])

    def test_quantiles_take_real_sorted_values_without_numpy(self):
        values = [10, 20, 30, 40]
        self.assertEqual(pilot._percentile(values, 0.25), 20)
        self.assertEqual(pilot._percentile(values, 0.75), 30)
        self.assertEqual(pilot._median(values), 25)
        self.assertEqual(pilot._median([80, 90]), 85)
        self.assertEqual(pilot._median([40, 50, 60]), 50)
        self.assertIsNone(pilot._percentile([], 0.5))
        self.assertIsNone(pilot._median([]))


class PilotExportTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"ZT_DATA_DIR": self._tmp.name})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_export_contains_only_aggregates_and_no_job_title(self):
        trail.append("interview", 58, "后端开发实习生")
        trail.append("diagnosis", 45)
        pilot.import_payload(
            _payload("friend-a", [_event("e1", score=70)]), "a.json"
        )

        exported = pilot.export_summary()
        text = json.dumps(exported, ensure_ascii=False)

        self.assertEqual(exported["kind"], "zhitu_pilot_summary")
        for forbidden in (
            "job_title",
            "后端开发实习生",
            "answers",
            "resume",
            "event_id",
            "created_at",
        ):
            self.assertNotIn(forbidden, text)
        self.assertNotIn("event_id", exported)
        self.assertNotIn("by_event", exported)
        # 导出物里所有日期字段都只到 YYYY-MM-DD，不存在具体时刻。
        self.assertRegex(exported["generated_at"], r"^\d{4}-\d{2}-\d{2}$")
        for row in exported["by_day"]:
            self.assertRegex(row["date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertNotIn("T", row["date"])

    def test_clear_imported_leaves_local_trail_untouched(self):
        trail.append("interview", 58, "后端开发实习生")
        trail.append("diagnosis", 45)
        pilot.import_payload(
            _payload("friend-a", [_event("e1", score=70)]), "a.json"
        )
        self.assertEqual(len(_stored_events()), 1)

        removed = pilot.clear_imported()

        self.assertEqual(removed, 1)
        self.assertEqual(len(trail.load_all()), 2, "本机 trail.json 一个点都不能少")
        self.assertEqual(_stored_events(), [])
        self.assertFalse(os.path.exists(pilot_files_path()))
        self.assertEqual(pilot.sources(), [])
        self.assertEqual(pilot.summary()["events"]["total"], 2)


def _run_app(code: str, *, dev: bool, data_dir: str):
    env = os.environ.copy()
    env.pop("ZT_DEV", None)
    env["ZT_DEV"] = "1" if dev else "0"
    env["ZT_HEADLESS"] = "1"
    # 单测禁止真实外网：显式关掉开发者端启动时的情报抓取。
    env["ZT_INTEL_AUTOFETCH"] = "0"
    env["ZT_DATA_DIR"] = data_dir
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )


class PilotRouteTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self._tmp.cleanup()

    def test_dev_off_pilot_is_404(self):
        code = (
            "import app\n"
            "c = app.app.test_client()\n"
            "print(c.get('/__dev/pilot').status_code)\n"
            "print(c.get('/__dev/pilot/export').status_code)\n"
            "print(c.post('/__dev/pilot/clear').status_code)\n"
        )
        out = _run_app(code, dev=False, data_dir=self._tmp.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["404", "404", "404"])

    def test_dev_on_page_import_and_export(self):
        sample = Path(self._tmp.name) / "sample.json"
        sample.write_bytes(
            _payload("friend-a", [_event("e1", score=73, created_at="2026-11-01T09:00:00")])
        )
        code = (
            "import io\n"
            "import app\n"
            "c = app.app.test_client()\n"
            "page = c.get('/__dev/pilot')\n"
            "html = page.get_data(as_text=True)\n"
            "print(page.status_code, '试点数据' in html, '不会上传' in html)\n"
            f"raw = open({str(sample)!r}, 'rb').read()\n"
            "r = c.post('/__dev/pilot/import', data={'file': (io.BytesIO(raw), 'sample.json')},"
            " content_type='multipart/form-data')\n"
            "print(r.status_code)\n"
            "html = c.get('/__dev/pilot').get_data(as_text=True)\n"
            "print('friend-a' in html, '73' in html)\n"
            "body = c.get('/__dev/pilot/export').get_data(as_text=True)\n"
            "print('zhitu_pilot_summary' in body, 'job_title' in body)\n"
        )
        out = _run_app(code, dev=True, data_dir=self._tmp.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            out.stdout.split(),
            ["200", "True", "True", "302", "True", "True", "True", "False"],
        )


if __name__ == "__main__":
    unittest.main()
