from collections import Counter
from colorsys import rgb_to_hsv
from dataclasses import dataclass
import re
from time import monotonic, sleep

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from utils import logger


MALES = ("沈星回", "黎深", "祁煜", "秦彻", "夏以昼")
CATALOG = tuple((x, y) for y in (706, 892) for x in (108, 286, 466))
SLOTS = ((138, 260), (134, 404), (316, 260), (476, 260), (316, 416), (476, 416))
LEVEL = re.compile(r"^(?:[Ll][Vv][.]?\s*)?(\d{1,2})$")


@dataclass(frozen=True)
class Card:
    tile: int
    level: int
    color: str
    selected: bool


def hsv_at(frame, x, y, radius=3):
    b, g, r = np.median(frame[y - radius:y + radius + 1, x - radius:x + radius + 1, :3]
                        .reshape(-1, 3), axis=0) / 255
    hue, saturation, value = rgb_to_hsv(r, g, b)
    return hue * 180, saturation * 255, value * 255


def swatch(frame, x, y):
    # 星谱图标中心可能被高光洗白，使用周围仍有颜色的像素。
    patch = frame[y - 5:y + 6, x - 5:x + 6, :3].reshape(-1, 3)
    samples = []
    for b, g, r in patch / 255:
        hue, sat, value = rgb_to_hsv(r, g, b)
        if sat >= 0.15 and value >= 0.62:
            samples.append(hue * 180)
    if len(samples) < 10:
        return None
    groups = {"红": (0, 10), "黄": (12, 33), "绿": (36, 86),
              "蓝": (88, 117), "紫": (120, 149), "粉": (150, 174)}
    counts = {color: sum(lo <= hue < hi for hue in samples) for color, (lo, hi) in groups.items()}
    counts["红"] += sum(hue >= 174 for hue in samples)
    winner = max(counts, key=counts.get)
    return winner if counts[winner] >= 0.6 * len(samples) else None


def selected(frame, tile):
    x, y = CATALOG[tile]
    hue, sat, value = hsv_at(frame, x + 142, y + 6)
    return (hue <= 8 or hue >= 173) and sat >= 85 and 145 <= value <= 230


def improving_swap(cards, team, wanted):
    best = None
    for old in cards:
        if not old.selected or not old.level or not team[old.color]:
            continue
        if team[old.color] <= wanted[old.color]:
            continue
        for new in cards:
            if new.selected or new.level < old.level or team[new.color] >= wanted[new.color]:
                continue
            score = (new.level - old.level, wanted[new.color] - team[new.color])
            if best is None or score > best[0]:
                best = (score, old, new)
    return best[1:] if best else None


@AgentServer.custom_action("BattleTeamSelect")
class BattleTeamSelect(CustomAction):
    """在共用编队界面识别当前队伍与候选思念，确认有收益后保存。"""

    def frame(self, context):
        return context.tasker.controller.post_screencap().wait().get()

    def click(self, context, x, y):
        return not context.tasker.stopping and context.tasker.controller.post_click(x, y).wait().status.succeeded

    def read(self, context, name, frame, **param):
        override = {"recognition": {"type": "OCR", "param": param}}
        return context.run_recognition(name, frame, {name: override})

    def wait_for(self, context, edit, timeout=4):
        until = monotonic() + timeout
        while monotonic() < until and not context.tasker.stopping:
            frame = self.frame(context)
            if frame is not None and frame.shape[:2] == (1280, 720):
                node = "智能编队编辑已打开" if edit else "智能编队面板"
                hit = context.run_recognition(node, frame)
                if hit and hit.hit:
                    # 编辑器也有一键上阵文字，退出时必须额外排除编辑器。
                    editor = context.run_recognition("智能编队编辑已打开", frame) if not edit else None
                    if not editor or not editor.hit:
                        return frame
            sleep(0.2)
        return None

    def candidates(self, context, frame):
        labels = self.read(context, "智能编队卡面文字", frame, roi=[96, 845, 542, 224],
                           expected=list(MALES))
        if not labels or not labels.hit:
            return None, []
        names = {male for item in labels.filtered_results for male in MALES if male in item.text}
        if len(names) != 1:
            return None, []
        cards = []
        for tile, (x, y) in enumerate(CATALOG):
            color = swatch(frame, x + 22, y + 23)
            if color is None:
                continue
            is_selected = selected(frame, tile)
            if not is_selected:
                badge = self.read(context, "智能编队卡面文字", frame, roi=[x + 62, y - 6, 77, 29],
                                  expected=["队伍", "队[12]"])
                if badge and badge.hit:
                    continue
            label = self.read(context, "智能编队卡面文字", frame, roi=[x + 10, y + 104, 51, 25],
                              expected=["[0-9]{1,2}"], only_rec=True)
            match = LEVEL.fullmatch(label.best_result.text.strip()) if label and label.hit else None
            if match is not None:
                cards.append(Card(tile, int(match[1]), color, is_selected))
        return names.pop(), cards

    def verify_selection(self, context, old, new, before):
        expected = before.copy()
        expected[old.tile] = False
        expected[new.tile] = True
        until = monotonic() + 3
        while monotonic() < until and not context.tasker.stopping:
            frame = self.frame(context)
            if frame is not None and frame.shape[:2] == (1280, 720):
                if all(selected(frame, tile) == on for tile, on in expected.items()):
                    return frame
            sleep(0.2)
        return None

    def run(self, context, argv):
        policy = context.get_node_data("智能编队配置")["attach"]
        if not policy.get("优先匹配战场星谱"):
            return self.RunResult(success=True)
        if self.wait_for(context, edit=False) is None:
            return self.RunResult(success=False)
        if not self.click(context, 392, 842):
            return self.RunResult(success=False)
        frame = self.wait_for(context, edit=True)
        if frame is None:
            logger.warning("未打开思念编辑页")
            return self.RunResult(success=False)

        male, cards = self.candidates(context, frame)
        allowed = policy.get("限定男主")
        permitted = male and (male == allowed if allowed else
                              policy.get("男主范围") == "所有男主都用" or policy.get(male))
        slots = [swatch(frame, x, y) for x, y in SLOTS]
        team = Counter(slots)
        wanted = Counter(swatch(frame, x, 148) for x in range(63, 196, 26))
        wanted.pop(None, None)
        swap = improving_swap(cards, team, wanted) if permitted and None not in team else None
        if not swap:
            logger.info(f"保留{male}现有月卡" if male else "男主未识别，保留现有月卡")
            return self.RunResult(success=self.click(context, 38, 70) and
                                  self.wait_for(context, edit=False) is not None)
        old, new = swap
        before = {tile: selected(frame, tile) for tile in range(len(CATALOG))}
        x, y = CATALOG[old.tile]
        if not self.click(context, x + 65, y + 55):
            return self.RunResult(success=False)
        # 先确认旧卡已卸下，再选择候选。异常时退出编辑器，放弃本次更改。
        until = monotonic() + 2
        removed = False
        while monotonic() < until and not context.tasker.stopping:
            current = self.frame(context)
            if current is not None and current.shape[:2] == (1280, 720):
                removed = not selected(current, old.tile)
                if removed:
                    break
            sleep(0.2)
        x, y = CATALOG[new.tile]
        after = None
        if removed and self.click(context, x + 65, y + 55):
            after = self.verify_selection(context, old, new, before)
        if after is None:
            logger.warning("未确认换卡，退出编辑")
            return self.RunResult(success=self.click(context, 38, 70) and
                                  self.wait_for(context, edit=False) is not None)
        updated = Counter(swatch(after, x, y) for x, y in SLOTS)
        team[old.color] -= 1
        team[new.color] += 1
        if updated != team:
            logger.warning("换卡后星谱与预期不符，取消编辑")
            return self.RunResult(success=self.click(context, 38, 70) and
                                  self.wait_for(context, edit=False) is not None)
        confirm = context.run_recognition("智能编队编辑已打开", after)
        if not confirm or not confirm.hit:
            return self.RunResult(success=False)
        x, y, w, h = confirm.box
        if not self.click(context, x + w // 2, y + h // 2):
            return self.RunResult(success=False)
        if self.wait_for(context, edit=False) is None:
            return self.RunResult(success=False)
        logger.info(f"将{male}的{old.color}色月卡 Lv.{old.level}换成{new.color}色月卡 Lv.{new.level}")
        return self.RunResult(success=True)
