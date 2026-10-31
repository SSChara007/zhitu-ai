# -*- coding: utf-8 -*-
"""llm.chat 的空响应兜底：某些模型输出预算不够时会返回空串而不是报错。

实测：DeepSeek 官网 deepseek-flash 在 max_tokens=700 时对诊断提示词直接返回空内容，
把预算翻倍到 1600 就正常了。这里用假客户端锁住这段行为，不需要真 Key。
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import llm  # noqa: E402


class _FakeCompletions:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs.get("max_tokens"))
        text = self.contents.pop(0) if self.contents else ""
        message = SimpleNamespace(content=text, refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class TestEmptyResponseEscalation(unittest.TestCase):
    def setUp(self):
        self._saved = (llm._client, llm._client_version)

    def tearDown(self):
        llm._client, llm._client_version = self._saved

    def _install(self, contents):
        fake = _FakeCompletions(contents)
        llm._client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
        llm._client_version = "test"
        return fake

    def test_empty_then_content_doubles_budget(self):
        fake = self._install(["", '{"ok": true}'])
        out = llm.chat("s", "u", json_mode=True, max_tokens=700)
        self.assertEqual(out, '{"ok": true}')
        self.assertEqual(fake.calls, [700, 1400])

    def test_budget_capped_and_error_raised(self):
        fake = self._install(["", "", "", ""])
        with self.assertRaises(llm.LLMError) as ctx:
            llm.chat("s", "u", json_mode=True, max_tokens=700)
        self.assertEqual(ctx.exception.kind, "error")
        # 700 → 1400 → 2800 → 4000（到顶后不再翻倍，直接报错）
        self.assertEqual(fake.calls, [700, 1400, 2800, 4000])

    def test_normal_response_untouched(self):
        fake = self._install(["正常内容"])
        out = llm.chat("s", "u", max_tokens=900)
        self.assertEqual(out, "正常内容")
        self.assertEqual(fake.calls, [900])

    def test_truncated_json_escalates(self):
        """JSON 模式下半截 JSON（长报告被截断）也要翻倍重试。"""
        fake = self._install(['{"issues": [1, 2', '{"issues": [1, 2]}'])
        out = llm.chat("s", "u", json_mode=True, max_tokens=700)
        self.assertEqual(out, '{"issues": [1, 2]}')
        self.assertEqual(fake.calls, [700, 1400])

    def test_truncated_plain_text_not_retried(self):
        """非 JSON 模式的普通文本不该因为不以 } 结尾就被重试。"""
        fake = self._install(["这句话没有结尾符号"])
        out = llm.chat("s", "u", max_tokens=700)
        self.assertEqual(out, "这句话没有结尾符号")
        self.assertEqual(fake.calls, [700])


if __name__ == "__main__":
    unittest.main()
