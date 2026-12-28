import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from custom.action import bounty_hunt


class SmartBountyTest(unittest.TestCase):
    def test_inventory_log_names_selected_boss(self):
        totals = {"红漪": 3124, "蓝弧": 10953, "黄璃": 3341, "绿珥": 16892, "粉珀": 30421, "紫辉": 3214}
        stock = {(color, tier): total if tier == "普通" else 0
                 for color, total in totals.items() for tier in bounty_hunt.WEIGHTS}
        with patch.object(bounty_hunt.logger, "info") as info:
            self.assertEqual(bounty_hunt.choose_boss(stock), "黑礼帽")
        self.assertEqual(info.call_args_list, [
            call("结晶加权库存｜红漪 3124 · 蓝弧 10953 · 黄璃 3341 · "
                 "绿珥 16892 · 粉珀 30421 · 紫辉 3214"),
            call("选择零点追踪黑礼帽（红蓝）"),
        ])

    def test_lowest_color_and_missing_data(self):
        for boss, pair in bounty_hunt.BOSSES.items():
            stock = {(c, t): 100 for colors in bounty_hunt.BOSSES.values()
                     for c in colors for t in bounty_hunt.WEIGHTS}
            stock[pair[1], "珍贵"] = 0
            stock[pair[0], "普通"] = 1000
            self.assertEqual(bounty_hunt.choose_boss(stock), boss)
            del stock[pair[1], "普通"]
            self.assertIsNone(bounty_hunt.choose_boss(stock))

    def test_all_levels_and_partial_stars(self):
        img = np.zeros((1280, 720, 3), np.uint8)
        for level, stars in enumerate(bounty_hunt.STARS, 1):
            for i, (x, y) in enumerate(stars):
                img[y-4:y+5, x-4:x+5] = (110, 200, 245)
                expected = level if i == 2 else level - 1 or None
                self.assertEqual(bounty_hunt.highest_stage(img, lambda n: True), expected)
        self.assertEqual(bounty_hunt.highest_stage(img, lambda n: n < 8), 7)
        self.assertIsNone(bounty_hunt.highest_stage(img, lambda n: False))

    def test_count(self):
        self.assertEqual(bounty_hunt.number("1,240"), 1240)
        self.assertEqual(bounty_hunt.number("1.2万"), 12000)
        self.assertIsNone(bounty_hunt.number("8O"))

    def setUp(self):
        self.ctx = Mock()
        self.ctx.tasker.stopping = False
        self.ctx.override_pipeline.return_value = True
        self.capture = self.ctx.tasker.controller.post_screencap.return_value.wait.return_value.get
        self.capture.return_value = np.zeros((1280, 720, 3), np.uint8)

    def select(self, stage):
        args = SimpleNamespace(custom_action_param=json.dumps({"阶段": stage}))
        return bounty_hunt.SmartBounty().run(self.ctx, args).success

    def test_inventory_selects_only_one_boss(self):
        with patch.object(bounty_hunt, "read_stock", return_value={}):
            self.assertFalse(self.select("库存"))
        self.ctx.override_pipeline.assert_not_called()
        stock = {(c, t): 1 for pair in bounty_hunt.BOSSES.values()
                 for c in pair for t in bounty_hunt.WEIGHTS}
        stock["紫辉", "珍贵"] = 0
        with patch.object(bounty_hunt, "read_stock", return_value=stock):
            self.assertTrue(self.select("库存"))
        nodes = self.ctx.override_pipeline.call_args.args[0]
        self.assertEqual([n for n in nodes if nodes[n]["enabled"]], ["智能追踪_呼呼"])

    @patch.object(bounty_hunt, "sleep")
    def test_stage_must_stay_visible(self, _sleep):
        frame = self.capture.return_value
        for x, y in bounty_hunt.STARS[4]:
            frame[y-4:y+5, x-4:x+5] = (100, 200, 240)
        self.capture.side_effect = [frame, np.zeros_like(frame), frame, frame]
        self.assertFalse(self.select("三星"))
        self.ctx.override_pipeline.assert_not_called()
        self.assertTrue(self.select("三星"))
        nodes = self.ctx.override_pipeline.call_args.args[0]
        self.assertEqual([n for n in nodes if nodes[n]["enabled"]], ["智能追踪关卡5"])

    def test_sweep_options(self):
        task = json.loads((ROOT / "assets/resource/tasks/Fight_BountyHunt.json").read_bytes())
        option = task["option"]["智能零点追击次数"]
        self.assertEqual(option["default_case"], "追击至体力耗尽")
        path = ROOT / "assets/resource/base/pipeline/fight/bounty_hunt_smart.json"
        pipeline = json.loads(path.read_bytes())
        self.assertEqual(pipeline["智能追踪选择次数"]["next"], ["零点自动追击体力耗尽"])
        self.assertEqual(pipeline["智能追踪_黑礼帽"]["focus"], {"Node.Action.Succeeded": "进入零点追踪黑礼帽"})
        self.assertEqual(pipeline["智能追踪关卡9"]["focus"], {"Node.Action.Succeeded": "选择第9关（三星）"})
        cases = option["cases"]
        self.assertEqual([c["pipeline_override"]["智能追踪选择次数"]["next"] for c in cases],
                         [["零点自动追击1次"], ["零点自动追击10次"], ["零点自动追击体力耗尽"]])


if __name__ == "__main__":
    unittest.main()
