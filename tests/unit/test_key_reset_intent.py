# -*- coding: utf-8 -*-
"""回归：点「重置 API Key」之后，输入框必须真的回来。

真实故障：这台机器有机器级 DEEPSEEK_API_KEY 环境变量。重置只删了 config.json 里的
Key，resolve_provider 立刻回落到环境变量 → 首页仍显示"已配置" → 用户点了重置，
界面上什么都没变，也没有输入框。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import config  # noqa: E402


class ResetIntentTest(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("USERPROFILE")
        self._old_data = os.environ.get("ZT_DATA_DIR")
        self.tmp = tempfile.mkdtemp(prefix="zhitu_reset_")
        os.environ["USERPROFILE"] = self.tmp
        os.environ["ZT_DATA_DIR"] = self.tmp

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("USERPROFILE", None)
        else:
            os.environ["USERPROFILE"] = self._old_home
        if self._old_data is None:
            os.environ.pop("ZT_DATA_DIR", None)
        else:
            os.environ["ZT_DATA_DIR"] = self._old_data
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _cfg_path(self) -> Path:
        return Path(self.tmp) / "config.json"

    def test_reset_suppresses_env_key(self):
        """重置后：即使机器上还有 DEEPSEEK_API_KEY，也不能算"已配置"。"""
        config.save_api_key("sk-from-ui", "deepseek")
        self.assertTrue(config.clear_api_key())
        resolved = config.resolve_provider({"DEEPSEEK_API_KEY": "sk-env"}, config._load_local_config())
        self.assertEqual(resolved["key"], "", "重置后必须回到未配置状态，否则首页不会出现输入框")

    def test_saving_again_clears_the_reset_flag(self):
        config.save_api_key("sk-from-ui", "deepseek")
        config.clear_api_key()
        config.save_api_key("sk-new", "deepseek")
        cfg = json.loads(self._cfg_path().read_text(encoding="utf-8"))
        self.assertNotIn("api_key_reset", cfg)
        resolved = config.resolve_provider({"DEEPSEEK_API_KEY": "sk-env"}, config._load_local_config())
        self.assertEqual(resolved["key"], "sk-new")

    def test_ui_saved_key_outranks_env(self):
        """界面上填的 Key 是最新意图：不能被机器上的环境变量盖掉。"""
        config.save_api_key("sk-from-ui", "deepseek")
        resolved = config.resolve_provider({"DEEPSEEK_API_KEY": "sk-env"}, config._load_local_config())
        self.assertEqual(resolved["key"], "sk-from-ui")

    def test_legacy_config_without_source_still_prefers_env(self):
        """老配置（没有 api_key_source 标记）保持原优先级，避免行为突变。"""
        path = self._cfg_path()
        path.write_text(json.dumps({"provider": "deepseek", "api_key": "sk-old"}), encoding="utf-8")
        resolved = config.resolve_provider({"DEEPSEEK_API_KEY": "sk-env"}, config._load_local_config())
        self.assertEqual(resolved["key"], "sk-env")


if __name__ == "__main__":
    unittest.main()
