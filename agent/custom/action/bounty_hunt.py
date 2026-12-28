"""零点追踪库存和三星识别。坐标使用 MaaFW 短边 720 的截图。"""
from __future__ import annotations

import re
from time import sleep

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from utils import logger
from utils.params import parse_params


BOSSES = {"黑礼帽": ("红漪", "蓝弧"), "莱蒙": ("黄璃", "绿珥"), "呼呼": ("粉珀", "紫辉")}
WEIGHTS = {"普通": 1, "稀有": 3, "珍贵": 9}
# 每关数字右侧的三颗星，单独判断，避免把两颗星加上背景误算成三星。
STARS = (
    ((219, 184), (238, 192), (255, 199)),
    ((320, 278), (338, 286), (356, 292)),
    ((172, 376), (190, 383), (207, 390)),
    ((334, 505), (354, 507), (372, 510)),
    ((200, 626), (219, 633), (238, 639)),
    ((353, 723), (373, 727), (392, 729)),
    ((486, 603), (506, 602), (525, 601)),
    ((573, 465), (591, 474), (607, 482)),
    ((461, 334), (478, 343), (496, 349)),
)


def choose_boss(stock):
    totals = {}
    for colors in BOSSES.values():
        for color in colors:
            if any((color, tier) not in stock for tier in WEIGHTS):
                return None
            totals[color] = sum(stock[color, tier] * w for tier, w in WEIGHTS.items())
    boss = min(BOSSES, key=lambda name: min(totals[color] for color in BOSSES[name]))
    inventory = " · ".join(f"{color} {total}" for color, total in totals.items())
    colors = "".join(color[0] for color in BOSSES[boss])
    logger.info(f"结晶加权库存｜{inventory}")
    logger.info(f"选择零点追踪{boss}（{colors}）")
    return boss


def highest_stage(image, matches):
    if image.shape[:2] != (1280, 720):
        return None
    for level in range(9, 0, -1):
        for x, y in STARS[level - 1]:
            patch = image[y-8:y+9, x-8:x+9, :3]
            gold = ((patch >= (84, 182, 225)) & (patch <= (151, 216, 255))).all(axis=2)
            if np.count_nonzero(gold) < 60:
                break
        else:
            if matches(level):
                return level
    return None


def number(text):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([KM万]?)", text.upper().replace(",", ""))
    if not m or ("." in m[1] and not m[2]):
        return None
    return int(float(m[1]) * {"": 1, "K": 1000, "M": 1000000, "万": 10000}[m[2]])


def recognize(ctx, image, name, roi=None):
    override = {name: {"recognition": {"type": "OCR", "param": {"roi": roi}}}} if roi else {}
    result = ctx.run_recognition(name, image, override)
    return result if result and result.hit else None


def read_stock(ctx, image):
    labels = recognize(ctx, image, "智能追踪库存标签")
    stock = {}
    if not labels:
        return stock
    for item in labels.filtered_results:
        text = re.sub(r"\s", "", item.text)
        x, y, width, _ = item.box
        for match in re.finditer(r"(.{2})结晶[·.。•]?(稀有|普通|珍贵)", text):
            color, tier = match.groups()
            center = x + width * (match.start() + match.end()) / (2 * len(text))
            # 数量贴在图标右下，整页文字检测容易漏掉末位。按列单独识别。
            edge = min((201, 341, 482, 623), key=lambda right: abs(right - 55 - center))
            if abs(edge - 55 - center) > 42 or y < 260 or ctx.tasker.stopping:
                continue
            result = recognize(ctx, image, "智能追踪库存数字", [edge - 67, y - 35, 70, 25])
            if result:
                value = number(result.best_result.text.strip())
                if value is not None:
                    stock[color, tier] = value
    return stock


@AgentServer.custom_action("SmartBounty")
class SmartBounty(CustomAction):
    """只启用本轮识别到的 Boss 或三星关卡，导航、点击和扫荡由 Pipeline 执行。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        stage = parse_params(argv.custom_action_param, "阶段")["阶段"]
        controller = context.tasker.controller
        frame = controller.post_screencap().wait().get()
        if frame is None or frame.shape[:2] != (1280, 720) or context.tasker.stopping:
            return self.RunResult(success=False)

        if stage == "库存":
            boss = choose_boss(read_stock(context, frame))
            if not boss:
                logger.warning("六色结晶数量不完整，停止刷取")
                return self.RunResult(success=False)
            nodes = {f"智能追踪_{name}": {"enabled": name == boss} for name in BOSSES}
        elif stage == "三星":
            level = highest_stage(frame, lambda n: recognize(context, frame, f"智能追踪关卡{n}"))
            if not level:
                logger.warning("没有可确认的三星关卡")
                return self.RunResult(success=False)
            sleep(0.4)
            if context.tasker.stopping:
                return self.RunResult(success=False)
            stable = controller.post_screencap().wait().get()
            if stable is None or highest_stage(stable, lambda n: n == level) != level:
                logger.warning("三星标记发生变化，停止刷取")
                return self.RunResult(success=False)
            nodes = {f"智能追踪关卡{n}": {"enabled": n == level} for n in range(1, 10)}
        else:
            return self.RunResult(success=False)

        return self.RunResult(success=context.override_pipeline(nodes))
