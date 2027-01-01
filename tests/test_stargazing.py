import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from custom.action import stargazing, stargazing_vision as vision


def sky():
    return np.full((720, 1280, 3), 30, np.uint8)


def dot(image, x, y, r, value=255):
    yy, xx = np.mgrid[0:720, 0:1280]
    image[np.hypot(xx - x, yy - y) <= r] = value


def line(image, a, b, r, value=255):
    steps = int(np.hypot(b[0] - a[0], b[1] - a[1])) + 1
    for i in range(steps + 1):
        x, y = a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps
        xi, yi = int(round(x)), int(round(y))
        image[yi - r:yi + r + 1, xi - r:xi + r + 1] = value


class StargazingVisionTest(unittest.TestCase):
    def test_arrow_points_to_target(self):
        for degree in (0, 90, 200, 315):
            image = sky()
            for d in np.linspace(degree - 8, degree + 8, 120):
                t = np.radians(d)
                x, y = vision.CENTER[0] + 282 * np.cos(t), vision.CENTER[1] + 282 * np.sin(t)
                image[int(y) - 1:int(y) + 2, int(x) - 1:int(x) + 2] = 255
            arrow = vision.find_arrow(image)
            self.assertIsNotNone(arrow)
            self.assertAlmostEqual(arrow[0], np.cos(np.radians(degree)), delta=0.05)
            self.assertAlmostEqual(arrow[1], np.sin(np.radians(degree)), delta=0.05)
        self.assertIsNone(vision.find_arrow(sky()))

    def test_flash_order_keeps_repeats(self):
        series = np.full((60, 3), 1000.0)
        for frame, star in ((10, 1), (22, 0), (34, 2), (46, 1)):
            series[frame:frame + 4, star] = 1500
        self.assertEqual(vision.flash_order(series.tolist(), [i / 7 for i in range(60)]), [1, 0, 2, 1])
        self.assertEqual(vision.flash_order([], []), [])

    def test_constellation_lines(self):
        stars = [(250, 250), (400, 360), (560, 300), (480, 540)]
        edges = [(0, 1), (1, 2), (1, 3)]
        image = sky()
        for x, y in stars:
            dot(image, x, y, 6)
        cx, cy = vision.SAMPLE_CENTER
        small = [(cx + (x - 405) / 4, cy + (y - 395) / 4) for x, y in stars]
        for a, b in edges:
            line(image, small[a], small[b], 0, 220)
        found, score = vision.solve_constellation(image)
        self.assertGreaterEqual(score, stargazing.MIN_CONFIDENCE)
        name = lambda p: min(range(4), key=lambda i: np.hypot(p[0] - stars[i][0], p[1] - stars[i][1]))
        self.assertEqual({tuple(sorted((name(a), name(b)))) for a, b in found}, set(edges))
        self.assertFalse(vision.is_connected(image, stars[0], stars[1]))
        line(image, stars[0], stars[1], 1)
        self.assertTrue(vision.is_connected(image, stars[0], stars[1]))

    def test_empty_sky(self):
        lines, score = vision.solve_constellation(sky())
        self.assertEqual((lines, score), ([], 0.0))


class FakeGame:
    """按顺序播放画面文字。点击或滑动后进入下一幕。"""

    def __init__(self, scenes):
        self.scenes, self.index, self.touches = scenes, 0, []
        self.stopping = False
        self.controller = self
        self.tasker = self

    def post_screencap(self):
        return SimpleNamespace(wait=lambda: SimpleNamespace(get=sky))

    def touch(self, *args):
        self.touches.append(args)
        self.index = min(self.index + 1, len(self.scenes) - 1)
        return SimpleNamespace(wait=lambda: None)

    post_click = post_swipe = touch

    def run_recognition(self, name, image, override):
        x, y, w, h = override[name]["recognition"]["param"]["roi"]
        words = [SimpleNamespace(box=(a, b, 20, 20), text=t) for a, b, t in self.scenes[self.index]
                 if x <= a < x + w and y <= b < y + h]
        return SimpleNamespace(all_results=words)


class StargazeFlowTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(stargazing.Gazer, "wait")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_planet(self):
        color = [(300, 600, "长按屏幕上色")]
        game = FakeGame([[(400, 620, "开始观测")], color, color, [(380, 150, "观测成功"), (480, 570, "确定")],
                         [(290, 660, "退出"), (590, 660, "再观测一 次"), (300, 400, "隐光晶·标准"), (1150, 25, "75/720")]])
        with patch.object(stargazing.logger, "info") as info:
            stargazing.Gazer(game, 300).run()
        self.assertEqual(len(game.touches), 4)
        self.assertIn("获得 隐光晶·标准", info.call_args.args[0])

    def test_unknown_screen_stops_without_touching(self):
        game = FakeGame([[(600, 400, "购买体力"), (600, 500, "确定")]])
        with self.assertRaises(stargazing.GazeError):
            stargazing.Gazer(game, 300).run()
        self.assertEqual(game.touches, [])

    def test_help_is_limited(self):
        words = [(700, 660, "让他帮忙")]
        gazer = stargazing.Gazer(FakeGame([words]), 300)
        self.assertEqual([gazer.ask_help(words) for _ in range(4)], [True, True, True, False])

    def test_stop_request(self):
        game = FakeGame([[]])
        game.stopping = True
        with self.assertRaises(stargazing.GazeError):
            stargazing.Gazer(game, 300).run()


if __name__ == "__main__":
    unittest.main()
