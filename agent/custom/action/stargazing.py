import re
import time

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils import logger
from utils.params import parse_params

from . import stargazing_vision as vision

CENTER = vision.CENTER
# 星云画面底部的进度曲线不是星星。
NEBULA_BOTTOM = 520
MAX_HELP = 3
MIN_CONFIDENCE = 0.85


class GazeError(Exception):
    """观测无法继续，消息直接展示给用户。"""


class Gazer:
    """从点击「去观星」开始，完成一次观测，停在带「再观测一次」的结果页。"""

    def __init__(self, context: Context, max_seconds: float) -> None:
        self.context = context
        self.controller = context.tasker.controller
        self.deadline = time.monotonic() + max_seconds
        self.helped = 0

    # 基础操作
    def wait(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if self.context.tasker.stopping:
                raise GazeError("任务已停止")
            time.sleep(min(left, 0.2))

    def shot(self) -> np.ndarray:
        if self.context.tasker.stopping:
            raise GazeError("任务已停止")
        if time.monotonic() > self.deadline:
            raise GazeError("观测超时")
        image = self.controller.post_screencap().wait().get()
        if image is None or image.shape[:2] != (720, 1280):
            raise GazeError("画面不是 1280×720 横屏")
        return image

    def read(self, image: np.ndarray, roi=(0, 0, 1280, 720)) -> list[tuple[int, int, str]]:
        """返回 (中心 x, 中心 y, 文字)。"""
        detail = self.context.run_recognition(
            "观星_读取文字", image, {"观星_读取文字": {"recognition": {"param": {"roi": list(roi)}}}}
        )
        if detail is None:
            return []
        return [(r.box[0] + r.box[2] // 2, r.box[1] + r.box[3] // 2, r.text) for r in detail.all_results]

    def tap(self, x: float, y: float, wait: float = 1.0) -> None:
        self.controller.post_click(int(x), int(y)).wait()
        self.wait(wait)

    def drag(self, start, end, duration: int = 700, wait: float = 0.6) -> None:
        self.controller.post_swipe(int(start[0]), int(start[1]), int(end[0]), int(end[1]), duration).wait()
        self.wait(wait)

    # 寻星
    def seek(self) -> None:
        logger.info("寻找星星")
        for _ in range(24):
            image = self.shot()
            button = find_text(self.read(image, (260, 590, 280, 80)), "开始观测|开始观")
            if button:
                self.tap(*button, wait=0.2)
                self.play()
                return
            arrow = vision.find_arrow(image)
            if arrow:
                dx, dy = arrow[0] * 130, arrow[1] * 130
                self.drag((CENTER[0] + dx, CENTER[1] + dy), (CENTER[0] - dx, CENTER[1] - dy), 800, 0.7)
                continue
            target = vision.find_target(image)
            if target:
                self.drag(target, CENTER, 1000, 2.2)
            else:
                self.wait(0.8)
        raise GazeError("没能把星星对准镜头中心")

    # 三种小游戏
    def play(self) -> None:
        """闪烁在文字出现前后就会开始，所以一边截图一边判断类型。"""
        frames, times = [], []
        start = time.monotonic()
        while time.monotonic() - start < 16:
            image = self.shot()
            frames.append(image)
            times.append(time.monotonic() - start)
            if len(frames) % 4:
                continue
            text = join_text(self.read(image, (40, 20, 720, 690)))
            if re.search("剩余.*步", text):
                return self.constellation()
            if "长按" in text:
                return self.planet()
            if "记住" in text and "闪烁" in text:
                return self.nebula(frames, times, start)
            if "观测成功" in text:
                return None
        raise GazeError("没认出这颗星的观测方式")

    def planet(self) -> None:
        logger.info("观测星球，长按上色")
        for _ in range(9):
            self.controller.post_swipe(398, 564, 398, 564, 3500).wait()
            self.wait(1.5)
            if re.search("成功|确定", join_text(self.read(self.shot(), (100, 60, 600, 640)))):
                return
        raise GazeError("星球上色没有完成")

    def nebula(self, frames: list, times: list, start: float) -> None:
        logger.info("观测星云，记录闪烁顺序")
        for _ in range(5):
            while time.monotonic() - start < 40:
                image = self.shot()
                frames.append(image)
                times.append(time.monotonic() - start)
                if len(frames) % 3 == 0 and find_text(self.read(image, (30, 650, 740, 60)), "重置点亮|让他帮忙"):
                    break
            stars: list = []
            for frame in frames[len(frames) // 2 :]:
                found = [s for s in vision.find_stars(frame) if s[1] < NEBULA_BOTTOM]
                if len(found) > len(stars):
                    stars = found
            order = vision.flash_order([vision.star_brightness(f, stars) for f in frames], times)
            logger.debug(f"星云 {len(stars)} 颗星，截图 {len(frames)} 张，{times[-1]:.1f} 秒，顺序 {order}")
            self.wait(0.5)
            if self.light(stars, order):
                return
            button = find_text(self.read(self.shot(), (30, 650, 200, 60)), "重置点亮")
            if button:
                self.tap(button[0], button[1] - 25, 0.3)
            frames, times, start = [], [], time.monotonic()
        raise GazeError("没记对星云的闪烁顺序")

    def light(self, stars: list, order: list[int]) -> bool:
        """按顺序点亮，成功返回 True。「闪烁」重新出现表示点错了，正在重播。"""
        for index in order:
            self.tap(*stars[index], wait=1.2)
            if "闪烁" in join_text(self.read(self.shot(), (100, 60, 600, 200))):
                return False
        for _ in range(4):
            words = self.read(self.shot())
            text = join_text(words)
            if re.search("观测成功|确定", text):
                return True
            if "闪烁" in text:
                return False
            if not self.ask_help(words):
                self.wait(1)
        return False

    def constellation(self) -> None:
        logger.info("观测星座，连接星星")
        lines, confidence, solved = [], 0.0, None
        self.wait(1.2)
        for turn in range(6):
            image = self.shot()
            words = self.read(image)
            if "观测成功" in join_text(words):
                return
            button = find_text(words, "我可以|换我来|我自己来")
            if button and confidence >= MIN_CONFIDENCE:
                self.tap(*button, wait=0.8)
                image = self.shot()
            if confidence < MIN_CONFIDENCE:
                found, score = vision.solve_constellation(image)
                if score > confidence:
                    lines, confidence, solved = found, score, image
            logger.debug(f"星座 {len(lines)} 条线，可信度 {confidence:.2f}")
            if confidence < MIN_CONFIDENCE:
                if not self.ask_help(words):
                    if turn >= 4:
                        break
                    self.wait(1.5)
                continue
            left = [line for line in lines if not vision.is_connected(image, *line)]
            if not left and solved is not None:
                found, _ = vision.solve_constellation(solved, vision.FAINTEST_LEVEL)
                left = [line for line in found if not vision.is_connected(image, *line)]
                solved = None
            if not left:
                if not self.ask_help(words):
                    break
                continue
            for start, end in left:
                self.drag(start, end, 700, 0.9)
            self.wait(2.5)
        raise GazeError("星座没有连完")

    def ask_help(self, words: list) -> bool:
        """他主动询问时答应，否则点「让他帮忙」，每次观测最多 3 次。"""
        if self.helped >= MAX_HELP:
            return False
        button = find_text(words, "那你来|你继续|换你|好呀")
        if not button:
            button = find_text(words, "让他帮忙")
            if not button:
                return False
            button = (button[0], button[1] - 25)
        self.helped += 1
        logger.info("让他帮忙")
        self.tap(*button, wait=5)
        return True

    # 画面流转
    def run(self) -> None:
        idle = 0
        while True:
            image = self.shot()
            words = self.read(image)
            text = join_text(words)
            if "再观测一" in text.replace(" ", ""):
                rewards = [word for *_, word in words if re.search("[・·•]", word) and not re.search(r"\d/\d", word)]
                logger.info("观测完成" + (f"，获得 {'、'.join(rewards)}" if rewards else ""))
                return
            if self.step(words, text):
                idle = 0
                continue
            idle += 1
            if idle > 14:
                logger.debug(f"观星停在未知画面：{text[:200]}")
                raise GazeError("停在了没见过的画面")
            self.wait(1.2)

    def step(self, words: list, text: str) -> bool:
        """处理一个已知画面，没认出返回 False。"""
        if "断线重连失败" in text:
            raise GazeError("游戏断线了")
        if "观星等级提升" in text or "点击空白" in text:
            self.tap(640, 688, 1.5)
            return True
        if "观测成功" in text and (button := find_text(words, "^确定")):
            # 使用天文命名，之后可以在图鉴里改名。
            self.tap(*button, wait=4)
            return True
        if button := find_text(words, "开始观测"):
            self.tap(*button, wait=0.2)
            self.play()
            return True
        if "重置寻星" in text:
            self.seek()
            return True
        if re.search("剩余.*步", text) and "重置连线" in text:
            self.constellation()
            return True
        return False


def find_text(words: list, pattern: str) -> tuple[int, int] | None:
    return next(((x, y) for x, y, word in words if re.search(pattern, word)), None)


def join_text(words: list) -> str:
    return " ".join(word for *_, word in words)


@AgentServer.custom_action("Stargaze")
class Stargaze(CustomAction):
    """完成一次家园观星。参数 max_seconds 为单次观测的最长秒数，默认 300。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            max_seconds = float(parse_params(argv.custom_action_param).get("max_seconds", 300))
            Gazer(context, max_seconds).run()
        except (GazeError, ValueError) as error:
            logger.error(f"观星没有完成：{error}")
            return self.RunResult(success=False)
        return self.RunResult(success=True)
