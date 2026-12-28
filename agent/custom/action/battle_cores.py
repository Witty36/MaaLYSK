import re
from time import monotonic, sleep

from maa.agent.agent_server import AgentServer
from utils import logger

from .battle_team import BattleTeamSelect


# 面板左右栏，分别读数值完整区域。每项必须读到调整前与调整后。
PANEL = {
    "生命": (222, 501, 145, 33),
    "防御": (222, 541, 145, 33),
    "暴伤": (220, 583, 147, 33),
    "虚弱增伤": (220, 667, 147, 33),
    "攻击": (474, 501, 136, 33),
    "暴击": (474, 541, 136, 33),
}
PAIR = re.compile(r"(\d+(?:\.\d+)?)%?\s*[>＞→]\s*(\d+(?:\.\d+)?)")
PRESET = re.compile(r"^(.*(?:暴击|暴伤|虚弱|混合|平衡)流)")


def format_gain(gain):
    return f"{gain:+.1%}" if gain is not None else "未确认"


def conservative_gain(panel):
    """实际搭档主属性不明时，比较攻防血三种缩放下的最差收益。"""
    if set(panel) != set(PANEL):
        return None
    before, after = (dict(zip(panel, values)) for values in zip(*panel.values()))

    def crit(stats):
        return 1 + min(stats["暴击"] / 100, 1) * max(stats["暴伤"] / 100 - 1, 0)

    if any(before[key] <= 0 or after[key] <= 0 for key in ("攻击", "防御", "生命")):
        return None
    crit_gain = crit(after) / crit(before)
    weak_gain = (100 + after["虚弱增伤"]) / (100 + before["虚弱增伤"])
    scaling = min(after[key] / before[key] for key in ("攻击", "防御", "生命"))
    return scaling * crit_gain * min(1, weak_gain) - 1


@AgentServer.custom_action("BattleCoreSelect")
class BattleCoreSelect(BattleTeamSelect):
    """比较游戏给出的推荐芯核，全部队伍通过收益检查才应用。"""

    def ocr(self, context, frame, roi, expected):
        result = self.read(context, "智能编队卡面文字", frame, roi=roi, expected=expected)
        return result.filtered_results if result and result.hit else []

    def tap_text(self, context, frame, roi, expected):
        hits = self.ocr(context, frame, roi, expected)
        if len(hits) != 1:
            return False
        x, y, w, h = hits[0].box
        return self.click(context, x + w // 2, y + h // 2)

    def panel(self, context, timeout=4):
        until = monotonic() + timeout
        while monotonic() < until and not context.tasker.stopping:
            frame = self.frame(context)
            if frame is not None and frame.shape[:2] == (1280, 720):
                if self.ocr(context, frame, [115, 150, 490, 70], ["推荐芯核配置"]):
                    return frame
            sleep(0.2)
        return None

    def read_stats(self, context, frame):
        stats = {}
        for key, roi in PANEL.items():
            hits = self.ocr(context, frame, list(roi), [".+"])
            text = "".join(item.text for item in sorted(hits, key=lambda item: item.box[0]))
            match = PAIR.search(text.replace(",", ""))
            if match:
                stats[key] = tuple(float(value) for value in match.groups())
        return stats

    def score(self, context, frame):
        return conservative_gain(self.read_stats(context, frame))

    def stable_score(self, context, frame, baseline):
        stats = self.read_stats(context, frame)
        if set(stats) != set(PANEL) or any(stats[k][0] != baseline[k][0] for k in PANEL):
            return None
        again = self.wait_for_stats(context, timeout=2)
        if again is None or self.read_stats(context, again) != stats:
            return None
        return conservative_gain(stats)

    def wait_for_stats(self, context, timeout=4):
        until = monotonic() + timeout
        while monotonic() < until and not context.tasker.stopping:
            frame = self.frame(context)
            if frame is not None and frame.shape[:2] == (1280, 720):
                if self.ocr(context, frame, [115, 447, 330, 53], ["配置前后属性对比"]):
                    return frame
            sleep(0.2)
        return None

    def menu(self, context, frame):
        if not self.ocr(context, frame, [123, 320, 133, 44], ["配置方案"]):
            return {}
        if not self.click(context, 580, 405):
            return {}
        sleep(0.55)
        frame = self.panel(context)
        if frame is None:
            return {}
        choices = {}
        for item in self.ocr(context, frame, [155, 490, 382, 192], ["暴击流", "暴伤流", "虚弱流", "混合流", "平衡流"]):
            match = PRESET.match(item.text)
            if match:
                choices[match[1]] = item.box
        return choices

    def choose(self, context, box, name):
        x, y, w, h = box
        if not self.click(context, x + w // 2, y + h // 2):
            return None
        until = monotonic() + 4
        while monotonic() < until and not context.tasker.stopping:
            frame = self.wait_for_stats(context, timeout=1)
            if frame is not None and self.ocr(context, frame, [238, 378, 312, 63], [re.escape(name)]):
                return frame
        return None

    def tune(self, context, frame):
        baseline = self.read_stats(context, frame)
        if set(baseline) != set(PANEL):
            return None
        original = self.stable_score(context, frame, baseline)
        selected = self.ocr(context, frame, [238, 378, 312, 63],
                            ["暴击流", "暴伤流", "虚弱流", "混合流", "平衡流"])
        selected = PRESET.match(selected[0].text) if len(selected) == 1 else None
        best_score = original
        best_name = selected[1] if original is not None and selected else None
        current = None
        choices = self.menu(context, frame)
        if not choices:
            return None
        for index, name in enumerate(choices):
            if index:
                choices_now = self.menu(context, frame)
            else:
                choices_now = choices
            if name not in choices_now:
                return None
            frame = self.choose(context, choices_now[name], name)
            if frame is None:
                return None
            current = name
            gain = self.stable_score(context, frame, baseline)
            logger.info(f"芯核方案{name}的估算收益为 {format_gain(gain)}")
            if gain is not None and (best_score is None or gain > best_score):
                best_score, best_name = gain, name
        if best_name is None:
            # 默认方案可能没出现在下拉列表中，当前画面必须能复核。
            return self.stable_score(context, frame, baseline)
        if current != best_name:
            box = self.menu(context, frame).get(best_name)
            frame = self.choose(context, box, best_name) if box else None
        return self.stable_score(context, frame, baseline) if frame is not None else None

    def run(self, context, argv):
        frame = self.wait_for(context, edit=False)
        if frame is None or not self.tap_text(context, frame, [90, 1180, 237, 72], ["推荐芯核"]):
            return self.RunResult(success=False)
        sleep(0.9)
        frame = self.panel(context)
        if frame is None:
            return self.RunResult(success=False)
        dual = context.get_node_data("轨道选择第一队")["enabled"]
        tabs = ["队伍1", "队伍2"] if dual else []
        gains = []
        for tab in tabs or [None]:
            if tab:
                frame = self.panel(context)
                if frame is None or not self.tap_text(context, frame, [150, 260, 390, 60], [tab[:2] + r"\s*" + tab[-1]]):
                    break
                sleep(0.65)
                frame = self.wait_for_stats(context)
            if frame is None:
                break
            gains.append(self.tune(context, frame))
        frame = self.frame(context)
        if frame is None:
            return self.RunResult(success=False)
        preview = (context.get_node_data(argv.node_name).get("attach") or {}).get("只预览芯核", False)
        qualified = (len(gains) == max(1, len(tabs)) and all(g is not None and g >= 0 for g in gains)
                     and any(g > 0.02 for g in gains))
        apply = qualified and not preview
        if gains:
            names = ("第一编队", "第二编队") if dual else ("当前编队",)
            summary = "，".join(f"{name} {format_gain(gain)}" for name, gain in zip(names, gains))
            logger.info(f"芯核估算收益，{summary}")
        label = "全部应用" if apply else "取消"
        if not self.tap_text(context, frame, [130, 1025, 458, 95], [f"^{label}$"]):
            if not self.click(context, 580, 405):
                return self.RunResult(success=False)
            sleep(0.55)
            frame = self.panel(context)
            if frame is None or not self.tap_text(context, frame, [130, 1025, 458, 95], ["^取消$"]):
                return self.RunResult(success=False)
            apply = False
        if apply:
            sleep(0.7)
            frame = self.frame(context)
            if frame is not None and self.ocr(context, frame, [80, 300, 560, 660], ["应用至全部编队"]):
                if not self.tap_text(context, frame, [100, 535, 525, 450], ["^确定$"]):
                    return self.RunResult(success=False)
        returned = self.wait_for(context, edit=False) is not None
        if returned:
            if apply:
                logger.info("应用推荐芯核")
            elif preview and qualified:
                logger.info("芯核预览达到应用条件，保留原芯核")
            else:
                logger.info("保留原芯核")
        return self.RunResult(success=returned)
