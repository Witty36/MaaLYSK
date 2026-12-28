from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from itertools import combinations
import json
import re
from time import monotonic, sleep

from maa.agent.agent_server import AgentServer
from utils import logger

from .battle_team import BattleTeamSelect, MALES, SLOTS, hsv_at, swatch


@dataclass(frozen=True)
class Memory:
    name: str
    level: int
    color: str
    checked: bool
    occupied: bool
    x: int
    y: int


def coverage(colors, wanted):
    return sum((colors & wanted).values())


def format_spectrum(colors):
    return "、".join(f"{color or '未识别'} {count}" for color, count in colors.items() if count > 0) or "未识别"


def plan_moons(cards, colors, wanted):
    """只用空闲卡，不降低替换位等级。按一次换多张后的覆盖度比较。"""
    worn = [card for card in cards if card.checked]
    free = defaultdict(list)
    for card in cards:
        if not card.checked and not card.occupied and wanted[card.color] > colors[card.color]:
            free[card.color].append(card)
    candidates = [card for group in free.values()
                  for card in sorted(group, key=lambda c: (-c.level, c.name))[:4]]
    best_score = (coverage(colors, wanted), 0, 0)
    best = []
    for count in range(1, min(4, len(worn), len(candidates)) + 1):
        for old in combinations(worn, count):
            old = sorted(old, key=lambda card: card.level)
            remainder = colors - Counter(card.color for card in old)
            if sum(remainder.values()) != sum(colors.values()) - count:
                continue
            for new in combinations(candidates, count):
                new = sorted(new, key=lambda card: card.level)
                if any(a.level > b.level for a, b in zip(old, new)):
                    continue
                after = remainder + Counter(card.color for card in new)
                score = (coverage(after, wanted), -count, sum(c.level for c in new))
                if score[0] > best_score[0] or (best and score > best_score):
                    best_score = score
                    best = list(zip(old, new))
    return best


def plan_teams(teams):
    """比较优先给哪一队配卡，空闲思念只有一份。"""
    orders = ([0],) if len(teams) == 1 else ([0, 1], [1, 0])
    best_score = None
    best = {}
    for order in orders:
        reserved = set()
        plans = {}
        scores = []
        changes = 0
        for index in order:
            team = teams[index]
            if not team:
                continue
            cards = [Memory(**card) for card in team["cards"] if card["name"] not in reserved]
            colors, wanted = Counter(team["colors"]), Counter(team["wanted"])
            swaps = plan_moons(cards, colors, wanted)
            plans[index] = swaps
            changes += len(swaps)
            for old, new in swaps:
                colors[old.color] -= 1
                colors[new.color] += 1
                reserved.add(new.name)
            scores.append((coverage(colors, wanted), sum(wanted.values())))
        score = sum(n == count for n, count in scores), sum(n for n, _ in scores), -changes
        if best_score is None or score > best_score:
            best_score, best = score, plans
    return best


@AgentServer.custom_action("BattleRosterSelect")
class BattleRosterSelect(BattleTeamSelect):
    """翻页搜集当前队伍的月卡，按卡名重新定位后保存。"""

    columns = (108, 286, 466)
    max_pages = 28

    def scroll(self, context, down):
        if context.tasker.stopping:
            return False
        start, end = (1040, 890) if down else (870, 1130)
        job = context.tasker.controller.post_swipe(364, start, 364, end, 650)
        if not job.wait().status.succeeded:
            return False
        sleep(0.45)
        return True

    def read_page(self, context, frame, male=None):
        result = self.read(context, "智能编队卡面文字", frame, roi=[100, 692, 530, 458],
                           expected=list(MALES))
        if not result or not result.hit:
            return male, {}, set()
        known = {}
        signature = set()
        for item in result.filtered_results:
            text = re.sub(r"\s+", "", item.text)
            role = next((name for name in MALES if text.startswith(name)), None)
            if not role or len(text) < len(role) + 2 or (male and role != male):
                continue
            male = role
            left, label_y, width, _ = item.box
            name = re.sub(r"[·•.。・:：]", "", text)
            signature.add(name)
            x = min(self.columns, key=lambda c: abs(c + 72 - left - width / 2))
            y = label_y - 148
            if abs(y - 706) <= 5:
                y = 706
            elif abs(y - 892) <= 5:
                y = 892
            if not 695 <= y <= 985:
                continue
            color = swatch(frame, x + 22, y + 22)
            if color is None:
                continue
            hue, sat, value = hsv_at(frame, x + 142, y + 5)
            checked = bool((hue <= 8 or hue >= 173) and sat >= 85 and 145 <= value <= 230)
            badge = self.read(context, "智能编队卡面文字", frame, roi=[x + 60, y - 9, 79, 32],
                              expected=["队伍", r"队\s*[12]"])
            level = self.read(context, "智能编队卡面文字", frame, roi=[x + 10, y + 104, 58, 28],
                              expected=["[0-9]{2}"], only_rec=True)
            match = re.fullmatch(r"(?:[Ll][Vv]?\.?\s*)?(\d{2})", level.best_result.text.strip()) if level and level.hit else None
            if match and 10 <= int(match[1]) <= 80:
                known[name] = Memory(name, int(match[1]), color, checked, bool(badge and badge.hit),
                                     x + 71, y + 72)
        return male, known, signature

    def walk(self, context, male=None, down=True):
        previous = None
        for _ in range(self.max_pages):
            frame = self.wait_for(context, edit=True, timeout=2)
            if frame is None:
                return
            male, cards, signature = self.read_page(context, frame, male)
            if not signature:
                return
            yield male, cards
            if signature == previous or not self.scroll(context, down):
                return
            previous = signature

    def locate(self, context, male, name):
        frame = self.wait_for(context, edit=True, timeout=2)
        if frame is not None:
            card = self.read_page(context, frame, male)[1].get(name)
            if card:
                return card
        for direction in (False, True):
            for _, cards in self.walk(context, male, direction):
                if name in cards:
                    return cards[name]
        return None

    def cancel(self, context):
        return self.click(context, 38, 70) and self.wait_for(context, edit=False) is not None

    def wait_for_colors(self, context, colors, frame=None):
        until = monotonic() + 4
        while monotonic() < until and not context.tasker.stopping:
            if frame is not None and frame.shape[:2] == (1280, 720):
                if Counter(swatch(frame, x, y) for x, y in SLOTS) == colors:
                    return frame
            sleep(0.25)
            frame = self.frame(context)
        return None

    def open_editor(self, context):
        if self.wait_for(context, edit=False) is None or not self.click(context, 392, 842):
            return None
        return self.wait_for(context, edit=True)

    def scan(self, context, policy):
        frame = self.open_editor(context)
        if frame is None:
            return False, None
        for _ in range(4):
            colors = Counter(swatch(frame, x, y) for x, y in SLOTS)
            wanted = Counter(swatch(frame, x, 148) for x in range(63, 196, 26))
            if None not in colors and sum(wanted.values()) > wanted[None]:
                break
            sleep(0.55)
            frame = self.wait_for(context, edit=True, timeout=2)
            if frame is None:
                return False, None
        wanted.pop(None, None)
        male, _, _ = self.read_page(context, frame)
        allowed = policy.get("限定男主")
        eligible = male and (male == allowed if allowed else
                             policy.get("男主范围") == "所有男主都用" or policy.get(male))
        if not eligible or None in colors or not wanted:
            logger.info(f"保留原编队，{male or '男主未识别'}，当前星谱 {format_spectrum(colors)}，"
                        f"关卡要求 {format_spectrum(wanted)}")
            return self.cancel(context), None
        if coverage(colors, wanted) == sum(wanted.values()):
            logger.info(f"{male}编队已满谱")
            return self.cancel(context), None

        cards = {}
        for _, page in self.walk(context, male):
            cards.update(page)
        logger.info(f"读取{male}月卡 {len(cards)} 张")
        return self.cancel(context), {
            "male": male, "colors": dict(colors), "wanted": dict(wanted),
            "cards": [asdict(card) for card in cards.values()],
        }

    def apply_plan(self, context, team, swaps):
        frame = self.open_editor(context)
        if frame is None:
            return False, False
        colors = Counter(team["colors"])
        male = team["male"]
        if self.wait_for_colors(context, colors, frame) is None:
            logger.warning("编队星谱未稳定，保留原卡")
            return self.cancel(context), False
        for old, new in swaps:
            current = self.locate(context, male, old.name)
            if (not current or not current.checked or current.level != old.level or current.color != old.color
                    or not self.click(context, current.x, current.y)):
                return self.cancel(context), False
            current = self.locate(context, male, old.name)
            if not current or current.checked:
                return self.cancel(context), False
            target = self.locate(context, male, new.name)
            if (not target or target.checked or target.occupied or target.color != new.color
                    or target.level < old.level or not self.click(context, target.x, target.y)):
                return self.cancel(context), False
            target = self.locate(context, male, new.name)
            if not target or not target.checked:
                return self.cancel(context), False
            colors[old.color] -= 1
            colors[new.color] += 1

        frame = self.wait_for_colors(context, colors, self.wait_for(context, edit=True))
        if frame is None:
            logger.warning("换卡后星谱与预期不符，取消编辑")
            return self.cancel(context), False
        confirm = context.run_recognition("智能编队编辑已打开", frame)
        if not confirm or not confirm.hit:
            return False, False
        x, y, width, height = confirm.box
        saved = self.click(context, x + width // 2, y + height // 2) and self.wait_for(context, edit=False) is not None
        if saved:
            for old, new in swaps:
                logger.info(f"将{old.name} Lv.{old.level}换成{new.name} Lv.{new.level}")
        return saved, saved

    def switch_team(self, context, index):
        if not self.click(context, (123, 176)[index], 715):
            return False
        sleep(0.8)
        frame = self.wait_for(context, edit=False)
        if frame is None:
            return False
        # 选中的号码圆点是深紫色，另一侧是灰色。
        hue, saturation, value = hsv_at(frame, (123, 176)[index] - 9, 715)
        return 110 <= hue <= 160 and saturation >= 34 and value < 215

    def run(self, context, argv):
        policy = context.get_node_data("智能编队配置")["attach"]
        if not policy.get("优先匹配战场星谱"):
            return self.RunResult(success=True)
        ok, team = self.scan(context, policy)
        if not ok:
            return self.RunResult(success=False)
        dual = context.get_node_data("轨道选择第一队")["enabled"]
        if dual and context.get_anchor("智能选卡后续") == "轨道选择第二队":
            return self.RunResult(success=context.override_pipeline({
                "智能编队配置": {"attach": {"第一队卡表": json.dumps(team, ensure_ascii=False)}}
            }))
        teams = [json.loads(policy.get("第一队卡表") or "null"), team] if dual else [team]
        plans = plan_teams(teams)
        swaps_count = sum(map(len, plans.values()))
        logger.info(f"计划更换 {swaps_count} 张月卡" if swaps_count else "保留现有月卡")
        updated = False
        current = int(dual)
        for index, swaps in plans.items():
            if not swaps:
                continue
            if dual and current != index and not self.switch_team(context, index):
                return self.RunResult(success=False)
            current = index
            ok, saved = self.apply_plan(context, teams[index], swaps)
            if not ok:
                return self.RunResult(success=False)
            updated |= saved
        if dual and current != 1 and not self.switch_team(context, 1):
            return self.RunResult(success=False)
        if updated and policy.get("重新编队后推荐芯核"):
            return self.RunResult(success=context.override_pipeline({"智能编队比较芯核": {"enabled": True}}))
        return self.RunResult(success=True)
