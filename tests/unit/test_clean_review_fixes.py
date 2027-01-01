# -*- coding: utf-8 -*-
"""干净评审（2027-01-02）修复的回归：
- P1-1 ZT.streamSSE：出错后不再触发 onDone；HTTP 非 2xx 保留服务端 {error} 文案；
- P1-2 保存 Key 的连通性验证走短超时 override（不再阻塞 ~140 秒）；
- P2-1 错误文案里服务商名称不再一律“硅基流动”；
- P2-2 新一轮面试 / 重新评估会清掉旧范文缓存 demo_answers；
- llm.chat 对 4xx（400/401/402/403/404）不重试。
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llm import LLMError
import llm
from services import cache_util, flow_actions

ROOT = Path(__file__).resolve().parents[2]
BASE = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")


def _stream_sse_code() -> str:
    a = BASE.index("    window.ZT = window.ZT || {};")
    b = BASE.index("    };\n  </script>", a) + len("    };")
    return BASE[a:b]


class SseReaderBehaviourTest(unittest.TestCase):
    """用 Node 跑真实的 ZT.streamSSE（喂假 fetch）。没有 node 就跳过。"""

    HARNESS = r"""
const code = __CODE__;
globalThis.window = globalThis;
function enc(obj) { return 'data: ' + JSON.stringify(obj) + '\n\n'; }
function makeFetch(frames, notOk) {
  let i = 0;
  return function () {
    if (notOk) {
      return Promise.resolve({ ok: false, status: 400, text: function () {
        return Promise.resolve(JSON.stringify({ error: '余额不足' }));
      } });
    }
    return Promise.resolve({ ok: true, body: { getReader: function () { return {
      read: function () {
        if (i < frames.length) {
          return Promise.resolve({ done: false, value: new TextEncoder().encode(frames[i++]) });
        }
        return Promise.resolve({ done: true });
      },
      cancel: function () { return Promise.resolve(); }
    }; } } });
  };
}
async function scenario(fetchImpl) {
  globalThis.fetch = fetchImpl;
  const res = { errors: [], done: 0, deltas: '' };
  await new Promise(function (resolve) {
    window.ZT.streamSSE('/x', null, {
      onDelta: function (p) { res.deltas += p; },
      onError: function (m) { res.errors.push(m); },
      onDone: function () { res.done += 1; resolve(); }
    });
    setTimeout(resolve, 80);
  });
  return res;
}
(async function () {
  eval(code);
  const r1 = await scenario(makeFetch([enc({ delta: '半句' }), enc({ error: '模型炸了' })]));
  const r2 = await scenario(makeFetch([enc({ delta: '第一块' }), enc({ delta: '第二块' }), enc({ done: true })]));
  const r3 = await scenario(makeFetch([], true));
  process.stdout.write(JSON.stringify({ error_then_close: r1, normal: r2, non_ok: r3 }));
})();
"""

    def test_stream_sse_error_and_normal_paths(self):
        node = shutil.which("node") or shutil.which("node.exe")
        if not node:
            self.skipTest("本机没有 node，跳过 SSE 读取器行为测试")
        js = self.HARNESS.replace("__CODE__", json.dumps(_stream_sse_code(), ensure_ascii=False))
        with tempfile.TemporaryDirectory(prefix="zhitu_sse_") as tmp:
            path = Path(tmp) / "probe.js"
            path.write_text(js, encoding="utf-8")
            out = subprocess.run(
                [node, str(path)], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=60,
            )
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        r = json.loads(out.stdout)
        # 1) 服务端先报错再关流：只触发 onError，不再 onDone（以前会把失败范文标成已加载）
        self.assertEqual(r["error_then_close"]["errors"], ["模型炸了"])
        self.assertEqual(r["error_then_close"]["done"], 0)
        self.assertEqual(r["error_then_close"]["deltas"], "半句")
        # 2) 正常流：delta 齐全、done 恰好一次
        self.assertEqual(r["normal"]["deltas"], "第一块第二块")
        self.assertEqual(r["normal"]["done"], 1)
        self.assertEqual(r["normal"]["errors"], [])
        # 3) HTTP 非 2xx：服务端文案（余额不足）要带出来，不再一律“请求失败”
        self.assertEqual(r["non_ok"]["errors"], ["余额不足"])
        self.assertEqual(r["non_ok"]["done"], 0)


class VerifyKeyBudgetTest(unittest.TestCase):
    def test_saved_key_verify_uses_short_override(self):
        src = (ROOT / "web" / "system.py").read_text(encoding="utf-8")
        a = src.index("def _verify_saved_key()")
        body = src[a:a + 1500]
        self.assertIn('"timeout": _PROBE_TIMEOUT_SECONDS', body)
        self.assertIn('"retries": 1', body)
        self.assertIn("override={", body)


class ProviderHintTest(unittest.TestCase):
    def test_hint_uses_provider_info_names(self):
        self.assertEqual(llm._provider_hint("zhipu"), "智谱 GLM")
        self.assertIn("Kimi", llm._provider_hint("moonshot"))
        self.assertEqual(llm._provider_hint("dashscope"), "通义千问")
        self.assertEqual(llm._provider_hint("siliconflow"), "硅基流动")
        self.assertEqual(llm._provider_hint("deepseek"), "DeepSeek 官网")
        self.assertEqual(
            llm._provider_hint("custom", base_url="https://api.moonshot.cn/v1"),
            "api.moonshot.cn",
        )


class DemoAnswersClearedTest(unittest.TestCase):
    def setUp(self):
        cache_util._CACHE.clear()

    def tearDown(self):
        cache_util._CACHE.clear()

    def test_new_questions_drop_stale_demo_answers(self):
        data = {
            "resume_plain": "简历", "jd": "运营",
            "questions": [{"id": "q1", "q": "旧题"}],
            "demo_answers": {"q1": "上一轮的范文"},
        }
        new_qs = [{"id": "q1", "q": "新题"}]
        with mock.patch("services.interview.generate_questions", return_value=new_qs), \
                mock.patch("services.flow_actions.cache_util.cached", side_effect=lambda sid, action, inputs, calc: (calc(), False)):
            flow_actions.questions(data, "sid-demo-1")
        self.assertNotIn("demo_answers", data, "新一轮面试还留着上一轮的范文")

    def test_evaluate_drops_stale_demo_answers(self):
        data = {"questions": [{"id": "q1", "q": "题"}], "interview_state": {"exchanges": []},
                "demo_answers": {"q1": "旧范文"}}
        answers = [{"id": "q1", "turns": [{"role": "user", "text": "答"}]}]
        with mock.patch("services.interview.collect_answers", return_value=answers), \
                mock.patch("services.interview.evaluate_answers", return_value={"overall_score": 70}):
            flow_actions.evaluate(data, "sid-demo-2", {})
        self.assertNotIn("demo_answers", data, "重新评估后范文还是上一次的")


class LlmNoRetryOn4xxTest(unittest.TestCase):
    def setUp(self):
        self._saved = (llm._client, llm._client_version)

    def tearDown(self):
        llm._client, llm._client_version = self._saved

    def _install_raising(self, status):
        calls = []

        class _Boom(Exception):
            status_code = status

        class _Completions:
            def create(self, **kwargs):
                calls.append(kwargs)
                raise _Boom("nope %s" % status)

        llm._client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
        llm._client_version = "test"
        return calls

    def test_404_is_not_retried(self):
        calls = self._install_raising(404)
        with self.assertRaises(LLMError):
            llm.chat("s", "u")
        self.assertEqual(len(calls), 1, "对端明确拒绝（404）不该重试")

    def test_500_still_retries(self):
        calls = self._install_raising(500)
        with self.assertRaises(LLMError):
            llm.chat("s", "u")
        self.assertGreaterEqual(len(calls), 2, "5xx 属于瞬时失败，应该重试")


if __name__ == "__main__":
    unittest.main()
