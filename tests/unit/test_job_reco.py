# -*- coding: utf-8 -*-
"""步骤 3 改版（2027-01-01）：AI 按简历推荐方向/岗位 + 选岗位生成「典型要求」。

作者确认的 B+C 方案：
- 不内置岗位/方向库；模型读简历给 3 个方向（理由引用简历词）+ 每方向 2~3 个岗位；
- 选岗位后模型写「典型要求」（不是实时招聘信息；禁止公司名/薪资/招聘时间/人数/正在招聘）；
- 实时岗位永远来自「自己粘贴 JD」或「去平台搜」（链接只带岗位名）；
- 下游 /jd/match 不变。
"""
import time
import unittest
from unittest import mock

import app as app_module
import config
from llm import LLMError
from services import job_reco
from services.session_keys import invalidate

_RECO = {
    "directions": [
        {"name": "数据分析", "why": "简历里有「用 Excel 整理报名数据」", "positions": ["数据分析实习生", "商业分析实习生", "运营数据分析"]},
        {"name": "新媒体运营", "why": "做过公众号内容更新", "positions": ["新媒体运营", "内容运营"]},
        {"name": "后端开发", "why": "简历里有 Python / Flask", "positions": ["后端开发实习生"]},
    ]
}
_TYPICAL = {
    "position": "数据分析实习生",
    "direction": "数据分析",
    "jd": "岗位职责：\n1. 整理业务数据、做基础分析；\n任职要求：\n1. 熟悉 Excel / SQL；\n加分项：了解 Python。",
    "confidence": "medium",
    "caveat": "",
}


class ParseRecommendTest(unittest.TestCase):
    def test_valid_directions_are_cleaned_and_capped(self):
        out = job_reco._parse_recommend(
            {
                "directions": [
                    {"name": " 数据分析 ", "why": " 有 Excel  ", "positions": ["数据分析实习生", " 数据分析实习生 ", "商业分析", "", "运营分析", "多出来的"]},
                    {"name": "", "why": "x", "positions": ["x"]},
                    {"name": "方向A", "why": "b", "positions": []},
                    {"name": "方向B", "why": "c", "positions": ["岗位B"]},
                    {"name": "方向C", "why": "d", "positions": ["岗位C"]},
                    {"name": "方向D", "why": "e", "positions": ["岗位D"]},
                ]
            }
        )
        self.assertEqual(len(out["directions"]), 3)
        first = out["directions"][0]
        self.assertEqual(first["name"], "数据分析")
        self.assertEqual(first["why"], "有 Excel")
        self.assertEqual(first["positions"], ["数据分析实习生", "商业分析", "运营分析"])
        self.assertEqual([d["name"] for d in out["directions"]], ["数据分析", "方向B", "方向C"])

    def test_bad_shapes_are_rejected(self):
        for bad in (None, [], "x", {"directions": "x"}, {"directions": []}, {"directions": [{"name": "a"}]}):
            self.assertIsNone(job_reco._parse_recommend(bad), bad)


class RecommendTest(unittest.TestCase):
    def test_returns_directions(self):
        with mock.patch("services.job_reco.chat", return_value='{"directions": [{"name": "数据分析", "why": "有 Excel", "positions": ["数据分析实习生"]}]}'):
            out, err = job_reco.recommend("简历：会用 Excel 做报名数据统计")
        self.assertEqual(err, "")
        self.assertEqual(out["directions"][0]["name"], "数据分析")

    def test_empty_resume(self):
        out, err = job_reco.recommend("   ")
        self.assertIsNone(out)
        self.assertIn("简历", err)

    def test_bad_json(self):
        with mock.patch("services.job_reco.chat", return_value="not json"):
            out, err = job_reco.recommend("简历")
        self.assertIsNone(out)
        self.assertIn("推荐", err)

    def test_llm_error_becomes_message(self):
        err = LLMError("余额不足，请先充值或换一个 Key。", kind="quota")
        with mock.patch("services.job_reco.chat", side_effect=err):
            out, message = job_reco.recommend("简历")
        self.assertIsNone(out)
        self.assertIn("余额不足", message)


class TypicalTest(unittest.TestCase):
    def test_returns_jd_and_meta(self):
        body = '{"jd": "岗位职责：做数据；任职要求：Excel", "confidence": "high", "caveat": ""}'
        with mock.patch("services.job_reco.chat", return_value=body):
            out, err = job_reco.typical("数据分析实习生", "数据分析")
        self.assertEqual(err, "")
        self.assertEqual(out["position"], "数据分析实习生")
        self.assertEqual(out["jd"], "岗位职责：做数据；任职要求：Excel")
        self.assertEqual(out["confidence"], "high")
        self.assertEqual(out["caveat"], "")

    def test_missing_jd_is_an_error(self):
        with mock.patch("services.job_reco.chat", return_value='{"jd": "", "confidence": "high"}'):
            out, err = job_reco.typical("数据分析实习生")
        self.assertIsNone(out)
        self.assertIn("要求", err)

    def test_missing_position(self):
        out, err = job_reco.typical("   ")
        self.assertIsNone(out)
        self.assertIn("岗位", err)

    def test_time_or_salary_claims_get_a_caveat(self):
        body = '{"jd": "岗位职责：数据；正在招聘 2 人，月薪 6k", "confidence": "low", "caveat": ""}'
        with mock.patch("services.job_reco.chat", return_value=body):
            out, _ = job_reco.typical("数据分析实习生")
        self.assertIn("请以实际招聘页为准", out["caveat"])
        self.assertTrue(out["caveat"].startswith("（文本里提到"))

    def test_unknown_confidence_is_dropped(self):
        body = '{"jd": "岗位职责：数据", "confidence": "very-high", "caveat": "x"}'
        with mock.patch("services.job_reco.chat", return_value=body):
            out, _ = job_reco.typical("数据分析实习生")
        self.assertEqual(out["confidence"], "")


class PlatformLinksTest(unittest.TestCase):
    def test_links_carry_only_the_position_name(self):
        links = job_reco.platform_links("数据分析实习生")
        names = [l["name"] for l in links]
        self.assertEqual(len(links), 7)
        for expected in ("实习僧", "牛客", "BOSS直聘", "猎聘", "智联招聘", "应届生求职网"):
            self.assertIn(expected, names)
        self.assertIn("keyword=%E6%95%B0%E6%8D%AE%E5%88%86%E6%9E%90%E5%AE%9E%E4%B9%A0%E7%94%9F", links[0]["url"])
        for link in links:
            self.assertTrue(link["url"].startswith("https://"))
            self.assertNotIn("简历", link["url"])

    def test_empty_or_blank(self):
        self.assertEqual(job_reco.platform_links(""), [])
        self.assertEqual(job_reco.platform_links("   "), [])
        self.assertEqual(len(job_reco.platform_links("  数据分析  ")), 7)

    def test_constants(self):
        self.assertIn("建议去真实招聘平台搜索对应岗位的真实招聘信息，获取JD", job_reco.SEARCH_HINT)
        self.assertIn("不是实时招聘信息", job_reco.DISCLAIMER)


class SessionKeysTest(unittest.TestCase):
    def test_jd_change_clears_choice_and_draft_but_keeps_reco(self):
        data = {"job_reco": {"directions": []}, "job_choice": {"position": "x"}, "jd_draft": "jd", "match": {}}
        removed = invalidate(data, "jd")
        self.assertIn("job_choice", removed)
        self.assertIn("jd_draft", removed)
        self.assertNotIn("job_reco", removed)
        self.assertIn("job_reco", data)

    def test_resume_change_clears_reco_too(self):
        data = {"job_reco": {}, "job_choice": {}, "jd_draft": "jd"}
        removed = invalidate(data, "resume")
        self.assertEqual(sorted(removed), ["jd_draft", "job_choice", "job_reco"])


class JdPageTest(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()
        self.sid = "jr-" + str(int(time.time() * 1000000))
        app_module._SESSIONS[self.sid] = {
            "_created_at": time.time(),
            "_last_seen": time.time(),
            "data": {"resume_plain": "王小雨 新闻学；会用 Excel 做报名数据统计；公众号运营"},
        }
        with self.client.session_transaction() as s:
            s["sid"] = self.sid

    def _data(self):
        return app_module._SESSIONS[self.sid]["data"]

    def test_page_without_reco_shows_button_and_the_advice_line(self):
        html = self.client.get("/jd").get_data(as_text=True)
        self.assertIn("步骤 3 · 选岗位方向", html)
        self.assertIn("让 AI 根据我的简历推荐方向", html)
        self.assertIn("建议去真实招聘平台搜索对应岗位的真实招聘信息，获取JD", html)
        self.assertIn("或者：自己上传 / 粘贴岗位 JD", html)

    def test_recommend_saves_directions_and_page_shows_them(self):
        with mock.patch.object(config, "check_api_key", return_value=(True, "")), \
                mock.patch("services.job_reco.recommend", return_value=(_RECO, "")):
            r = self.client.post("/jd/recommend")
        self.assertEqual(r.status_code, 302)
        self.assertIn("directions", self._data()["job_reco"])
        html = self.client.get("/jd").get_data(as_text=True)
        self.assertIn("数据分析", html)
        self.assertIn("简历里有「用 Excel 整理报名数据」", html)
        self.assertIn("商业分析实习生", html)
        self.assertIn("重新推荐", html)

    def test_typical_fills_draft_and_choice_with_platform_links(self):
        with mock.patch.object(config, "check_api_key", return_value=(True, "")), \
                mock.patch("services.job_reco.typical", return_value=(_TYPICAL, "")):
            r = self.client.post("/jd/typical", data={"direction": "数据分析", "position": "数据分析实习生"})
        self.assertEqual(r.status_code, 302)
        data = self._data()
        self.assertEqual(data["jd_draft"], _TYPICAL["jd"])
        self.assertEqual(data["job_choice"]["position"], "数据分析实习生")
        self.assertEqual(data["job_choice"]["jd_source"], "ai_typical")
        html = self.client.get("/jd").get_data(as_text=True)
        self.assertIn("已选：数据分析 · 数据分析实习生", html)
        self.assertIn("熟悉 Excel / SQL", html)  # 填进了 JD 框
        self.assertIn("建议去真实招聘平台搜索对应岗位的真实招聘信息，获取JD", html)
        self.assertIn("www.shixiseng.com/interns?keyword=", html)
        self.assertIn("www.zhipin.com", html)

    def test_typical_failure_does_not_touch_draft(self):
        self._data()["jd_draft"] = "旧草稿"
        with mock.patch.object(config, "check_api_key", return_value=(True, "")), \
                mock.patch("services.job_reco.typical", return_value=(None, "模型返回的不是可解析的岗位要求")):
            r = self.client.post("/jd/typical", data={"direction": "数据分析", "position": "数据分析实习生"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self._data()["jd_draft"], "旧草稿")
        self.assertNotIn("job_choice", self._data())

    def test_recommend_failure_is_flashed(self):
        with mock.patch.object(config, "check_api_key", return_value=(True, "")), \
                mock.patch("services.job_reco.recommend", return_value=(None, "模型返回的不是可解析的推荐结果")):
            r = self.client.post("/jd/recommend")
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("job_reco", self._data())
        html = self.client.get("/jd").get_data(as_text=True)
        self.assertIn("AI 这次没给成推荐", html)

    def test_typical_requires_position(self):
        with mock.patch.object(config, "check_api_key", return_value=(True, "")), \
                mock.patch("services.job_reco.typical") as fake:
            r = self.client.post("/jd/typical", data={"direction": "数据分析", "position": "  "})
        self.assertEqual(r.status_code, 302)
        fake.assert_not_called()

    def test_no_api_key_goes_to_setup(self):
        with mock.patch.object(config, "check_api_key", return_value=(False, "还没有配置 API Key。")):
            r = self.client.post("/jd/recommend")
        self.assertEqual(r.status_code, 302)
        self.assertIn("setup=1", r.headers.get("Location", ""))

    def test_diagnosis_button_points_to_new_step(self):
        from pathlib import Path

        html = (Path(__file__).resolve().parents[2] / "templates" / "diagnosis.html").read_text(encoding="utf-8")
        self.assertIn("下一步：选岗位方向 →", html)
        self.assertNotIn("下一步：粘贴岗位 JD", html)


if __name__ == "__main__":
    unittest.main()
