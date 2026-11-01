# -*- coding: utf-8 -*-
"""背景互动层静态资源测试：不启动服务、不执行 JS，只锁住关键约定。

这些断言防的是“以后重构时把降级入口或页面分级悄悄删掉”——
功能是否好看无法用单测判断，但入口和开关必须一直在。
"""
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCENE_JS = os.path.join(ROOT, "static", "js", "scene.js")
BASE_HTML = os.path.join(ROOT, "templates", "base.html")
REPORT_HTML = os.path.join(ROOT, "templates", "report.html")
DIAGNOSIS_HTML = os.path.join(ROOT, "templates", "diagnosis.html")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class TestSceneAssets(unittest.TestCase):
    def test_scene_js_exists_and_not_empty(self):
        self.assertTrue(os.path.isfile(SCENE_JS), "static/js/scene.js 不存在")
        self.assertGreater(os.path.getsize(SCENE_JS), 0)
        source = _read(SCENE_JS)
        # 画布挂在 ztField 上，且只声明一次 z-index:-2（压在渐变上、网格下）
        self.assertIn("ztField", source)
        self.assertIn("z-index:-2", source)

    def test_reduced_motion_and_scene_mode_judgements(self):
        source = _read(SCENE_JS)
        # 减弱动态效果必须真的被判断，而不只是写在注释里
        self.assertIn("prefers-reduced-motion", source)
        self.assertIn("isReduced", source)
        # 页面分级读的是 body 的 data-scene
        self.assertIn("data-scene", source)
        self.assertIn("dataset.scene", source)

    def test_base_template_wires_scene(self):
        source = _read(BASE_HTML)
        self.assertIn("js/scene.js", source)
        self.assertIn('data-scene="{% block scene_mode %}full{% endblock %}"', source)
        # defer 保证脚本执行时 .zt-bg 已经存在，canvas 才能插到正确位置
        self.assertIn("defer", source)

    def test_reading_pages_use_calm_mode(self):
        for path in (REPORT_HTML, DIAGNOSIS_HTML):
            source = _read(path)
            self.assertIn("{% block scene_mode %}calm{% endblock %}", source, path)


if __name__ == "__main__":
    unittest.main()
