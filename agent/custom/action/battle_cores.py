import re
from time import monotonic, sleep

from maa.agent.agent_server import AgentServer
from utils import logger
from utils.logger import plain, success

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
                hit = context.run_recognition("智能编队芯核面板", frame)
                if hit and hit.hit:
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

    def finish_application(self, context, resume):
        until = monotonic() + 5
        while monotonic() < until and not context.tasker.stopping:
            frame = self.frame(context)
            if frame is not None:
                prompt = context.run_recognition("智能编队芯核应用提示", frame)
                if prompt and prompt.hit:
                    if resume and "部分编队" not in re.sub(r"\s+", "", prompt.best_result.text):
                        if not self.run_step(context, "智能编队取消应用芯核"):
                            return False, False
                        panel = self.panel(context)
                        if panel is not None and not self.run_step(context, "智能编队取消芯核推荐"):
                            return False, False
                        return self.wait_for(context, edit=False) is not None, False
                    node = "智能编队确认部分芯核" if resume else "智能编队确认应用芯核"
                    if not self.run_step(context, node):
                        return False, False
                    return self.wait_for(context, edit=False) is not None, True
            if self.wait_for(context, edit=False, timeout=0.4) is not None:
                return True, True
            sleep(0.2)
        return False, False

    def menu(self, context, frame):
        if not self.ocr(context, frame, [123, 320, 133, 44], ["配置方案"]):
            return {}
        if not self.click(context, 580, 405):
            return {}
        sleep(1)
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
        sleep(1.2)
        until = monotonic() + 5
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
            plain(f"芯核方案{name}的估算收益为 {format_gain(gain)}")
            if gain is not None and (best_score is None or gain > best_score):
                best_score, best_name = gain, name
        if best_name is None:
            # 默认方案可能没出现在下拉列表中，当前画面必须能复核。
            best_name = current
        if current != best_name:
            box = self.menu(context, frame).get(best_name)
            frame = self.choose(context, box, best_name) if box else None
        gain = self.stable_score(context, frame, baseline) if frame is not None else None
        return (best_name, gain) if gain is not None else None

    def run(self, context, argv):
        result = self.optimize(context, argv)
        if result.success or context.tasker.stopping:
            return result
        if not self.recover_team(context, cores=True):
            return result
        plain("芯核推荐未完成，沿用当前芯核")
        resume = context.get_node_data("智能编队配置")["attach"].get("续战", False)
        dual = context.get_node_data("轨道选择第一队")["enabled"]
        return self.RunResult(success=self.verify_teams(context, dual, resume))

    def optimize(self, context, argv):
        if not self.run_step(context, "智能编队打开芯核推荐"):
            return self.RunResult(success=False)
        frame = self.panel(context)
        if frame is None:
            return self.RunResult(success=False)
        plain("开始装配芯核")
        settings = context.get_node_data("智能编队配置")["attach"]
        resume = settings.get("续战", False)
        dual = context.get_node_data("轨道选择第一队")["enabled"]
        if resume:
            locked = self.ocr(context, frame, [273, 234, 110, 65], ["已通关", "尽通关"])
            applicable = self.ocr(context, frame, [359, 1024, 249, 99], ["应用方案"])
            if not locked or not applicable:
                logger.debug("未确认续战芯核面板，保留原芯核")
                if not self.run_step(context, "智能编队取消芯核推荐"):
                    return self.RunResult(success=False)
                return self.RunResult(success=self.wait_for(context, edit=False) is not None)
        tabs = ["队伍1", "队伍2"] if dual else []
        selections = []
        for tab in tabs or [None]:
            if tab:
                frame = self.panel(context)
                if frame is None or not self.tap_text(context, frame, [150, 260, 390, 60], [tab[:2] + r"\s*" + tab[-1]]):
                    break
                sleep(1.2)
                frame = self.wait_for_stats(context)
            if frame is None:
                break
            selections.append(self.tune(context, frame))
        frame = self.frame(context)
        if frame is None:
            return self.RunResult(success=False)
        preview = (context.get_node_data(argv.node_name).get("attach") or {}).get("只预览芯核", False)
        gains = [selection[1] if selection is not None else None for selection in selections]
        qualified = (len(gains) == max(1, len(tabs)) and all(g is not None and g >= 0 for g in gains)
                     and any(g > 0.02 for g in gains))
        apply = qualified and not preview
        apply_node = "智能编队应用全部芯核" if dual else "智能编队应用芯核方案"
        node = apply_node if apply else "智能编队取消芯核推荐"
        if not self.run_step(context, node):
            if self.panel(context, timeout=0.7) is None or not self.click(context, 580, 405):
                return self.RunResult(success=False)
            sleep(0.55)
            frame = self.panel(context)
            if frame is None or not self.run_step(context, "智能编队取消芯核推荐"):
                return self.RunResult(success=False)
            apply = False
        if apply:
            returned, apply = self.finish_application(context, resume)
        else:
            returned = self.wait_for(context, edit=False) is not None
        if returned:
            if apply:
                teams = ("第一编队", "第二编队") if dual else ("第二编队" if resume else "",)
                for team, (name, gain) in zip(teams, selections):
                    prefix = f"{team}选择" if team else "选择"
                    success(f"{prefix}{name}，估算收益 {format_gain(gain)}")
            elif preview and qualified:
                plain("芯核预览达到应用条件，保留原芯核")
            else:
                plain("保留原芯核")
        return self.RunResult(success=returned)
