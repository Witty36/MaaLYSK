from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from itertools import combinations
import json
import re
from time import monotonic, sleep

from maa.agent.agent_server import AgentServer
from utils import logger
from utils.logger import plain

from .battle_database import read_archive, refresh_archive, roster_path, save_archive
from .battle_fingerprint import EDITOR_TOP, fingerprint, match_editor_card, matches as same_art, similar_name
from .battle_roster_scan import (
    ATTRIBUTES, CARD_LEFTS, LIST_BOTTOM, LIST_TOP, MAX_PAGES, ROLE_TABS, STUCK_END,
    album_layout, album_level_y, album_rank, archive_name, checked_items, count_stuck, selected_role, top_layout,
)
from .battle_score import archive_lineups, best_partner, coverage, male_order
from .battle_team import BattleTeamSelect, LEVEL, MALES, SLOTS, hsv_at, swatch


@dataclass(frozen=True)
class Memory:
    name: str
    level: int | None
    color: str | None
    checked: bool
    occupied: bool
    x: int
    y: int
    stars: int = 0
    rank: int = 0
    clipped: bool = False
    fingerprint: str = ""


@dataclass
class ArchivePool:
    cards: dict[str, Memory]
    unconfirmed: list[str]


def merge_card_reads(reads):
    """按卡名合并跨页读数，等级缺失时保留已确认的星级与星谱。"""
    cards = {}
    for name, observations in reads.items():
        votes = Counter((card.color, card.stars) for card in observations if card.stars in (4, 5))
        if not votes:
            continue
        (attributes, count), *others = votes.most_common(2)
        if others and count == others[0][1]:
            continue
        matches = [card for card in observations if (card.color, card.stars) == attributes]
        levels = Counter(card.level for card in matches if card.level is not None).most_common(2)
        level = levels[0][0] if levels and (len(levels) == 1 or levels[0][1] > levels[1][1]) else None
        image = next((card.fingerprint for card in matches if card.fingerprint), "")
        cards[name] = replace(matches[0], level=level, fingerprint=image, rank=max(card.rank for card in matches),
                              clipped=all(card.clipped for card in matches))
    return cards


def card_level(text):
    # 等级左边的图标短线与右边的虚边偶尔会被识别成标点。
    label = text.strip().lstrip("—–-").rstrip(",，").strip()
    match = LEVEL.fullmatch(label)
    if match:
        level = int(match[1])
    elif re.fullmatch(r"[018][1-8][0-9]", label):
        # 日月图标可能被 OCR 当作前置数字。只接受有实测依据的前缀。
        level = int(label[1:])
    else:
        return None
    return level if 1 <= level <= 80 else None


PARTNER_ALTERNATIVES = {
    "终极兵器X-02": ("冥罗之主",), "冥罗之主": ("终极兵器X-02",),
    "灵辉之王": ("暗蚀国王", "光猎"), "暗蚀国王": ("灵辉之王", "光猎"),
    "赤霄武神": ("利莫里亚海神",), "利莫里亚海神": ("赤霄武神",),
    "银翼恶魔": ("深渊主宰",), "终末之神": ("九黎司命",),
}


def card_quality(frame, cx, label_y):
    row = frame[label_y - 31:label_y - 14, cx + 5:cx + 90, :3].astype("int16")
    blue, green, red = row[..., 0], row[..., 1], row[..., 2]
    gold = (red > 170) & (red - blue > 60) & (green - blue > 40)
    bright = gold | ((row.max(axis=2) > 190) & (row.min(axis=2) > 120))
    lit = bright.sum(axis=0) >= 3
    stars = sum(bool(on) and (i == 0 or not lit[i - 1]) for i, on in enumerate(lit))
    if gold.sum() > bright.sum() / 2:
        stars = 5
    return stars if stars in (3, 4, 5) else 0, card_rank(frame, cx, label_y)


def card_rank(frame, cx, label_y):
    rank = 0
    for x1, x2, y1, y2 in ((-25, -17, -21, -14), (-17, -10, -27, -19), (-11, -3, -21, -14)):
        petal = frame[label_y + y1:label_y + y2, cx + x1:cx + x2, :3]
        rank += int(((petal.max(axis=2) > 185) & (petal.sum(axis=2) > 465)).sum() >= 10)
    return rank


def check_pixels(frame, x, y):
    patch = frame[y - 83:y - 48, x + 49:x + 96, :3].astype("int16")
    b, g, r = patch[..., 0], patch[..., 1], patch[..., 2]
    return int(((r > 155) & (r - g > 30) & (r - b > 15)).sum())


def format_spectrum(colors):
    return "、".join(f"{color or '未识别'} {count}" for color, count in colors.items() if count > 0) or "未识别"


def report_lineup(wanted, male, cards, team=""):
    heading = f"{team}战场星谱" if team else "战场星谱"
    plain(f"{heading} {format_spectrum(wanted)}")
    plain(f"预计上阵 {male}")
    for slot, label in (("日卡", "日冕思念"), ("月卡", "月晖思念")):
        names = "、".join(name.removeprefix(male) for name in cards[slot])
        plain(f"{label} {names}" if names else f"保留现有{label}")


def report_joint_lineups(teams, lineups=(), swaps=None):
    planned = {index: (male, cards) for index, male, cards in lineups}
    for index, label in enumerate(("第一编队", "第二编队")):
        team = teams[index]
        if index in planned:
            male, cards = planned[index]
            report_lineup(team["wanted"], male, cards, label)
        elif team and team["equipped"]:
            replacements = {old.name: new.name for old, new in (swaps or {}).get(index, ())}
            cards = {**team["equipped_by_slot"],
                     "月卡": [replacements.get(name, name) for name in team["equipped_by_slot"]["月卡"]]}
            report_lineup(team["wanted"], team["male"], cards, label)
        else:
            plain(f"{label}思念名单未确认，保留现有编队")


def editor_slot(frame):
    # 当前选中的日冕位或月晖位下沿有金色高亮。
    if frame is None or frame.shape[:2] != (1280, 720):
        return None
    y = 554
    left = frame[y:y + 5, 116:253, :3].mean(axis=(0, 1))
    right = frame[y:y + 5, 315:561, :3].mean(axis=(0, 1))
    delta = (left[2] - left[0]) - (right[2] - right[0])
    if abs(delta) < 15:
        return None
    return "日卡" if delta > 0 else "月卡"


def merge_candidates(cards, stored):
    # 四张已上阵月卡都已在本次画面核实，缓存仅用于列出备选。真正点击前仍逐张核对。
    if sum(card.checked for card in cards.values()) != 4:
        return False
    for name, attrs in stored.items():
        if name not in cards:
            cards[name] = Memory(name, attrs["等级"], attrs["星谱"], False, False, 0, 0)
    return True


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


def plan_teams(teams, prefer_second=True):
    """两队共用卡池，优先考虑第二队的星谱。"""
    orders = ([0],) if len(teams) == 1 else ([1, 0], [0, 1])
    best_score = None
    best = {}
    for order in orders:
        reserved = set()
        plans = {}
        scores = {}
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
            scores[index] = coverage(colors, wanted)
        score = scores.get(int(prefer_second), 0), sum(scores.values()), -changes
        if best_score is None or score > best_score:
            best_score, best = score, plans
    return best


def joint_lineups(teams, policy, prefer_second):
    order = (1, 0) if prefer_second else (0, 1)
    ranks = {name: index for index, name in enumerate(male_order(policy))}
    restricted = policy.get("限定男主")
    first, second = (teams[index] for index in order)
    if not first or not second or not first["equipped"] or not second["equipped"]:
        return ()
    people = {**first["archive"], **second["archive"]}
    if restricted:
        people = {name: group for name, group in people.items() if name == restricted}
    best = None
    for allow_transfer in (False, True):
        primary = archive_lineups(people, Counter(first["wanted"]), () if allow_transfer else second["equipped"])
        for male, (power, cards) in primary.items():
            wanted_cards = {name for group in cards.values() for name in group}
            transfer = bool(wanted_cards & set(second["equipped"]))
            if transfer and not prefer_second:
                selected = Counter(card["星谱"] for group in cards.values() for card in group.values())
                if coverage(selected, Counter(first["wanted"])) <= coverage(Counter(first["colors"]), Counter(first["wanted"])):
                    continue
            reserved = set(first["equipped"]) | wanted_cards
            alternatives = archive_lineups(people, Counter(second["wanted"]), reserved)
            for other, (other_power, other_cards) in alternatives.items():
                preference = (-ranks[male], -ranks[other]) if policy.get("启用男主优先级") else ()
                score = (*preference, power, power + other_power, not transfer)
                if best is None or score > best[0]:
                    primary_plan = order[0], male, cards
                    secondary_plan = order[1], other, other_cards
                    # 先保存让出卡片的阵容，再上阵刚释放的卡。
                    best = score, (secondary_plan, primary_plan) if transfer else (primary_plan, secondary_plan)
    return best[1] if best else ()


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

    def read_card_level(self, context, frame, roi):
        level = self.read(context, "智能编队卡面文字", frame, roi=roi, expected=["[0-9]"], only_rec=True)
        return card_level(level.best_result.text) if level and level.hit else None

    def archive_card(self, context, frame, left, y, stars, name):
        level = self.read_card_level(context, frame, [left + 20, y - 12, 27, 25])
        if level is None or level < 10:
            second = self.read_card_level(context, frame, [left + 19, y - 12, 32, 25])
            if level is None:
                level = second
            elif second is not None and level != second:
                level = None
        return Memory(name, level, swatch(frame, left + 20, y - 108), False, False, left + 79, y - 50,
                      stars, album_rank(frame, left, y), clipped=name.endswith(("…", "...")),
                      fingerprint=fingerprint(frame, left, y - 130, 158))

    def record_archive_card(self, context, reads, frame, left, y, card):
        # reads 仅属于当前日冕或月晖分组。翻页重叠时同图异名才需要复读。
        if card.name not in reads and card.fingerprint and card.color:
            candidates = [name for name, group in reads.items() if similar_name(name, card.name)
                          and any(old.stars == card.stars and old.color == card.color
                                  and same_art(old.fingerprint, card.fingerprint) for old in group)]
            if len(candidates) == 1:
                previous = candidates[0]
                votes = Counter()
                for pad in (5, 10):
                    result = self.read(context, "智能编队卡面文字", frame,
                                       roi=[left-pad, y+29, 158+2*pad, 35], expected=list(MALES), only_rec=True)
                    if result and result.hit:
                        hit = result.best_result
                        label = archive_name(hit.text)
                        if label in (previous, card.name):
                            votes[label] += hit.score
                winner = max((previous, card.name), key=lambda n: (not n.endswith(("…", "...")), votes[n]))
                if winner != previous:
                    reads[winner] = [replace(old, name=winner, clipped=card.clipped) for old in reads.pop(previous)]
                logger.debug(f"卡面指纹相符，合并{previous}和{card.name}，采用{winner}")
                card = replace(card, name=winner, clipped=winner.endswith(("…", "...")))
        reads[card.name].append(card)

    def read_page(self, context, frame, male=None, *, all_roles=False,
                  equipped=None, active_team=None, targets=None):
        result = self.read(context, "智能编队卡面文字", frame, roi=[92, 682, 548, 478],
                           expected=list(MALES))
        if not result or not result.hit:
            return male, {}, {}
        known = {}
        signature = {}
        for item in result.filtered_results:
            text = re.sub(r"\s+", "", item.text)
            role = next((name for name in MALES if text.startswith(name)), None)
            if not role or len(text) < len(role) + 2:
                continue
            name = re.sub(r"[·•.。・:：]", "", text)
            signature[name] = item.box[1]
            if not all_roles:
                if male and role != male:
                    continue
                male = role
            left, label_y, width, height = item.box
            x = min(self.columns, key=lambda c: abs(c + 72 - left - width / 2))
            y = label_y - 148
            if abs(y - 706) <= 5:
                y = 706
            elif abs(y - 892) <= 5:
                y = 892
            if not (EDITOR_TOP if targets is not None else 695) <= y <= 985 or height < 18:
                continue
            if targets is not None:
                name = match_editor_card(frame, x, label_y, name, targets)
                if not name:
                    continue
                hue, sat, value = hsv_at(frame, x + 142, y + 5)
                checked = bool((hue <= 8 or hue >= 173) and sat >= 85 and 145 <= value <= 230)
                badge = self.read(context, "智能编队卡面文字", frame, roi=[x + 51, y - 16, 96, 43],
                                  expected=["队伍", r"队\s*[12]"])
                attrs = targets[name]
                known[name] = Memory(name, attrs["等级"], attrs["星谱"], checked, bool(badge and badge.hit),
                                     x + 71, y + 72, attrs.get("星级", 0), attrs.get("阶数", 0),
                                     fingerprint=attrs.get("卡面指纹", ""))
                continue
            stars, rank = card_quality(frame, x + 72, label_y)
            hue, sat, value = hsv_at(frame, x + 142, y + 5)
            checked = bool((hue <= 8 or hue >= 173) and sat >= 85 and 145 <= value <= 230)
            badge = self.read(context, "智能编队卡面文字", frame, roi=[x + 51, y - 16, 96, 43],
                              expected=["队伍", r"队\s*[12]"])
            if equipped is not None:
                team_label = re.search(r"队(?:伍)?\s*([12])", badge.best_result.text) if badge and badge.hit else None
                if team_label and active_team is not None:
                    checked = int(team_label[1]) == active_team
                if checked:
                    equipped.add(name)
            color = swatch(frame, x + 22, y + 22)
            if color is None:
                continue
            # 只框等级数字，避免把左侧日月图标和右侧进阶徽标读成数字。
            parsed = self.read_card_level(context, frame, [x + 22, y + 102, 29, 40])
            if parsed is not None:
                known[name] = Memory(name, parsed, color, checked, bool(badge and badge.hit),
                                     x + 71, y + 72, stars, rank)
        return male, known, signature

    def walk(self, context, male=None, down=True, *, equipped=None, active_team=None, page_limit=None, targets=None):
        previous = None
        pages = self.max_pages if page_limit is None else page_limit
        for index in range(pages):
            frame = self.wait_for(context, edit=True, timeout=2)
            if frame is None:
                return
            male, cards, signature = self.read_page(context, frame, male, equipped=equipped, active_team=active_team,
                                                    targets=targets)
            if not signature:
                return
            yield male, cards
            if index + 1 == pages or signature == previous or not self.scroll(context, down):
                return
            previous = signature

    def locate(self, context, male, name):
        return self.locate_any(context, male, (name,))

    def locate_any(self, context, male, names, *, forward=False):
        targets = names if isinstance(names, dict) else None
        frame = self.wait_for(context, edit=True, timeout=2)
        if frame is not None:
            page = self.read_page(context, frame, male, targets=targets)[1]
            card = next((card for name, card in page.items() if name in names), None)
            if card:
                return card
        for direction in ((True, False, True) if forward else (False, True)):
            for _, cards in self.walk(context, male, direction, targets=targets):
                card = next((card for name, card in cards.items() if name in names), None)
                if card:
                    return card
        return None

    def cancel(self, context):
        return self.run_step(context, "智能编队退出编辑")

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
        if not self.run_step(context, "智能编队打开选卡页"):
            return None
        return self.wait_for(context, edit=True)

    def archive_positions(self, context, frame):
        # 同一帧分列读取，保留未完整露出的卡名用于判断滚动。
        positions = {}
        for left in CARD_LEFTS:
            result = self.read(context, "智能编队卡面文字", frame, roi=[left - 9, LIST_TOP, 178, LIST_BOTTOM - LIST_TOP],
                               expected=list(MALES))
            for item in result.filtered_results if result and result.hit else ():
                name = archive_name(item.text)
                if name:
                    positions[left, name] = item.box[1]
        return positions

    def album_step(self, context, name, point=None):
        if context.tasker.stopping:
            return False
        node = "思念档案" + name
        if point is None:
            return self.run_step(context, node)
        x, y = point
        override = {node: {"action": {"type": "Click", "param": {"target": [x-3, y-3, 6, 6]}}}}
        task = context.run_task(node, override)
        return bool(task and task.status.succeeded)

    def current_album_layout(self, context):
        # 仅观察当前画面。重置、切换布局及还原时均不滑动。
        for _ in range(3):
            if context.tasker.stopping:
                return None
            frame = self.frame(context)
            if frame is not None:
                positions = self.archive_positions(context, frame)
                layout = album_layout(positions)
                if layout:
                    return layout
                if not positions and self.album_empty(context, frame):
                    return "空"
            sleep(0.4)
        return None

    def album_empty(self, context, frame):
        empty = self.read(context, "智能编队卡面文字", frame, roi=[92, 320, 543, 792],
                          expected=["暂无.*思念", "没有.*思念", "无符合", "没有符合", "暂无结果"])
        return bool(empty and empty.hit)

    def album_top(self, context):
        # 仅在分组筛选生效后回顶，避免沿用上一组的滚动位置。
        last = None
        for _ in range(8):
            if not self.album_step(context, "回顶"):
                return None
            sleep(1.2)
            frame = self.frame(context)
            if frame is None:
                return None
            positions = self.archive_positions(context, frame)
            layout = top_layout(positions)
            if layout and last == set(positions):
                return layout
            if not positions and self.album_empty(context, frame):
                return "空"
            last = set(positions)
        return None

    def read_album_group(self, context, stars, reads):
        layout = self.album_top(context)
        if layout == "空":
            return True
        if layout != "正方形":
            return False
        previous = {}
        stuck = 0
        for page in range(MAX_PAGES):
            for repeat in range(2 if page == 0 else 1):
                if repeat:
                    sleep(1)
                if context.tasker.stopping:
                    return False
                frame = self.frame(context)
                if frame is None:
                    return False
                positions = self.archive_positions(context, frame)
                for (left, name), name_y in positions.items():
                    if name_y < LIST_TOP + 155 or name_y + 24 > LIST_BOTTOM:
                        continue
                    y = album_level_y(frame, left, name_y)
                    if y is None:
                        continue
                    card = self.archive_card(context, frame, left, y, stars, name)
                    self.record_archive_card(context, reads, frame, left, y, card)
            stuck = count_stuck(previous, positions, stuck)
            previous = positions or previous
            if stuck >= STUCK_END:
                return bool(previous and positions)
            if page + 1 < MAX_PAGES and not self.album_step(context, "换位翻页" if stuck else "向下翻页"):
                return False
        logger.warning("思念扫描达到翻页上限")
        return False

    def select_album_filters(self, context, requested):
        if not self.album_step(context, "打开筛选"):
            return False
        frame = self.frame(context)
        if frame is None:
            return False
        current = checked_items(frame, ATTRIBUTES)
        options = ("日冕", "月晖", "五星", "四星", "三星")
        for attempt in range(2):
            if current == requested:
                return True
            if attempt:
                logger.debug(f"重新选择思念筛选项，当前 {current}，目标 {requested}")
            for point in (*current, *requested):
                if point in current and point in requested:
                    continue
                if not self.album_step(context, "勾选" + options[ATTRIBUTES.index(point)]):
                    return False
            # 勾选动画可能晚于点击完成。先等画面更新，避免把已选中的项目再点掉。
            until = monotonic() + 4
            while not context.tasker.stopping:
                frame = self.frame(context)
                if frame is not None:
                    current = checked_items(frame, ATTRIBUTES)
                    if current == requested:
                        return True
                if monotonic() >= until:
                    break
                sleep(0.25)
            if context.tasker.stopping or frame is None:
                return False
        logger.debug(f"思念筛选未匹配，当前 {current}，目标 {requested}")
        return False

    def read_open_pool(self, context, slot):
        label = "日冕" if slot == "日卡" else "月晖"
        reads = defaultdict(list)
        for stars, grade in ((5, "五星"), (4, "四星")):
            requested = (ATTRIBUTES[0 if slot == "日卡" else 1], ATTRIBUTES[2 if stars == 5 else 3])
            if not self.select_album_filters(context, requested):
                logger.warning(f"{label}{grade}筛选未生效")
                return None
            if not self.album_step(context, "应用筛选") or not self.read_album_group(context, stars, reads):
                return None
        cards, pending = {}, []
        for name, observations in reads.items():
            card = self.confirm_archive_cell(observations, allow_clipped=True)
            if isinstance(card, Memory) and not card.clipped:
                cards[name] = card
            elif isinstance(card, Memory) and any(
                full.startswith(name.rstrip("….")) and not full.endswith(("…", "...")) for full in reads
            ):
                continue
            else:
                pending.append(name)
        return ArchivePool(cards, pending)

    @staticmethod
    def confirm_archive_cell(reads, *, allow_clipped=False):
        grades = Counter(read.stars for read in reads if read.stars).most_common(2)
        if not grades or len(grades) == 2 and grades[0][1] == grades[1][1]:
            return None
        stars = grades[0][0]
        if stars == 3:
            return 3
        reads = [read for read in reads if read.stars in (0, stars)]
        options = Counter(read.name for read in reads if read.name and not read.clipped).most_common(2)
        if not options and allow_clipped:
            options = Counter(read.name for read in reads if read.name).most_common(2)
        if not options or len(options) == 2 and options[0][1] == options[1][1]:
            return None
        name = options[0][0]
        colors = {card.color for card in reads if card.color is not None and card.name == name}
        if len(colors) != 1:
            return None
        matches = [replace(card, stars=stars) for card in reads if card.name == name and card.color in colors]
        return merge_card_reads({name: matches}).get(name)

    def scan(self, context, policy, active_team=None):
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
        if not eligible:
            return self.cancel(context), None
        path = roster_path(policy, male)
        status, people = read_archive(path)
        if status == "不可读":
            status, people = read_archive(path)
        if status == "不可读":
            logger.warning("档案无法读取，保留编队")
            return self.cancel(context), None
        stored = {name: attrs for name, attrs in people.get(male, {}).get("月卡", {}).items()
                  if attrs.get("星级") != 3 and attrs.get("等级") is not None}
        if status != "有效" or not stored or None in colors or not wanted:
            return self.cancel(context), None
        equipped_moons, equipped_suns = set(), set()
        cards = {}
        # 双队编辑页把当前队伍的卡排在各卡池顶部，只需核对前几屏。
        page_limit = 3 if active_team is not None else None
        for _, page in self.walk(context, male, equipped=equipped_moons, active_team=active_team,
                                 page_limit=page_limit):
            cards.update({name: card for name, card in page.items() if card.checked or name in stored})
            if active_team is not None and len(equipped_moons) == 4:
                if not policy.get("续战"):
                    merge_candidates(cards, stored)
                break
            if not policy.get("续战") and merge_candidates(cards, stored):
                break
        if active_team is not None and not policy.get("续战") and self.select_slots(context, "日卡"):
            for _ in self.walk(context, male, equipped=equipped_suns, active_team=active_team, page_limit=page_limit):
                if len(equipped_suns) == 2:
                    break
        if not self.cancel(context):
            return False, None
        logger.debug(f"读取{male}月卡 {len(cards)} 张")
        return True, {
            "male": male, "colors": dict(colors), "wanted": dict(wanted),
            "cards": [asdict(card) for card in cards.values()],
            "archive": people,
            "equipped": sorted(equipped_moons | equipped_suns) if len(equipped_moons) == 4 and len(equipped_suns) == 2 else [],
            "equipped_by_slot": {"日卡": sorted(equipped_suns), "月卡": sorted(equipped_moons)},
        }

    def select_slots(self, context, slot):
        frame = self.wait_for(context, edit=True)
        if editor_slot(frame) == slot:
            return True
        if frame is None:
            return False
        tab = "日冕位" if slot == "日卡" else "月晖位"
        return self.run_step(context, f"智能编队选择{tab}") and self.wait_for_slot(context, slot) is not None

    def wait_for_slot(self, context, slot, *, timeout=3):
        until = monotonic() + timeout
        while monotonic() < until and not context.tasker.stopping:
            frame = self.wait_for(context, edit=True, timeout=0.6)
            if editor_slot(frame) == slot:
                return frame
            sleep(0.2)
        return None

    def slot_empty(self, context, frame, index):
        x, y = SLOTS[index]
        node = "智能编队编辑空位"
        hit = context.run_recognition(node, frame, {
            node: {"recognition": {"type": "TemplateMatch", "param": {"roi": [x + 7, y + 14, 76, 68]}}}
        })
        return bool(hit and hit.hit)

    def clear_lineup(self, context):
        frame = self.wait_for(context, edit=True)
        if frame is None:
            return False
        positions = range(len(SLOTS))
        if all(self.slot_empty(context, frame, index) for index in positions):
            return True
        if not self.run_step(context, "智能编队一键清空"):
            return False
        until = monotonic() + 4
        while monotonic() < until and not context.tasker.stopping:
            frame = self.wait_for(context, edit=True, timeout=0.8)
            if frame is not None and all(self.slot_empty(context, frame, index) for index in positions):
                return True
            sleep(0.2)
        return False

    def wait_for_card_selected(self, context, slot, card, before):
        until = monotonic() + 5
        target = {card.name: {"星谱": card.color, "星级": card.stars, "卡面指纹": card.fingerprint}}
        baseline = check_pixels(before, card.x, card.y) if before is not None else 0
        sleep(1.3)
        while monotonic() < until and not context.tasker.stopping:
            frame = self.wait_for_slot(context, slot)
            if frame is None:
                continue
            result = self.read(context, "智能编队卡面文字", frame, roi=[92, 682, 548, 478], expected=list(MALES))
            if not result or not result.hit:
                continue
            found = False
            for item in result.filtered_results:
                name = re.sub(r"[\s·•.。・:：]", "", item.text)
                left, label_y, width, _ = item.box
                x = min(self.columns, key=lambda c: abs(c + 72 - left - width / 2)) + 71
                if match_editor_card(frame, x - 71, label_y, name, target) != card.name:
                    continue
                found = True
                y = label_y - 76
                hue, sat, value = hsv_at(frame, x + 71, y - 67)
                if (hue <= 8 or hue >= 173) and sat >= 85 and 145 <= value <= 230:
                    return True
                if before is not None and abs(x - card.x) <= 5 and abs(y - card.y) <= 8:
                    if check_pixels(frame, x, y) - baseline >= 120:
                        return True
                break
            if not found and not self.scroll(context, False):
                return False
            sleep(0.2)
        return False

    def stable_card_for_click(self, context, slot, male, name, attrs):
        """翻页后重新核对目标卡，等卡名与卡面位置稳定再点击。"""
        previous = None
        for _ in range(4):
            if context.tasker.stopping:
                break
            frame = self.wait_for_slot(context, slot, timeout=0.7)
            if frame is None:
                previous = None
                continue
            card = self.read_page(context, frame, male, targets={name: attrs})[1].get(name)
            if card and (card.checked or card.occupied):
                return None
            if card and previous and abs(card.x - previous.x) <= 3 and abs(card.y - previous.y) <= 3:
                return card, frame
            previous = card
            sleep(0.2)
        return None

    def place_lineup(self, context, male, lineup, *, rejected=None):
        for slot, cards in lineup.items():
            if not self.select_slots(context, slot):
                return False
            sorted_pool = context.run_task("思念档案选择品质排序")
            if not sorted_pool or not sorted_pool.status.succeeded:
                return False
            remaining = dict(cards)
            while remaining:
                card = self.locate_any(context, male, remaining, forward=True)
                if not card:
                    if rejected is not None:
                        rejected.update(remaining)
                    logger.debug(f"未找到{'、'.join(remaining)}")
                    return False
                if card.checked or card.occupied:
                    if rejected is not None:
                        rejected.add(card.name)
                    logger.debug(f"未核实{card.name}的可用状态或卡面数据")
                    return False
                stable = self.stable_card_for_click(context, slot, male, card.name, remaining[card.name])
                if stable is None:
                    logger.debug(f"未确认{card.name}在可点击位置")
                    return False
                card, before = stable
                if not self.click(context, card.x, card.y):
                    return False
                if not self.wait_for_card_selected(context, slot, card, before):
                    logger.debug(f"未确认{card.name}上阵")
                    return False
                del remaining[card.name]
        frame = self.wait_for(context, edit=True)
        expected = Counter(card["星谱"] for cards in lineup.values() for card in cards.values())
        return self.wait_for_colors(context, expected, frame) is not None

    def apply_lineup(self, context, male, lineup):
        if self.open_editor(context) is None:
            return False, False
        if not self.clear_lineup(context) or not self.place_lineup(context, male, lineup):
            return self.cancel(context), False
        return self.confirm(context)

    def confirm(self, context):
        if self.wait_for(context, edit=True) is None:
            return self.cancel(context), False
        saved = self.run_step(context, "智能编队保存编辑")
        return saved, saved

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
                    or target.level != new.level or target.level < old.level):
                return self.cancel(context), False
            before = self.frame(context)
            if (before is None or not self.click(context, target.x, target.y)
                    or not self.wait_for_card_selected(context, "月卡", target, before)):
                return self.cancel(context), False
            colors[old.color] -= 1
            colors[new.color] += 1

        frame = self.wait_for_colors(context, colors, self.wait_for(context, edit=True))
        if frame is None:
            logger.warning("换卡后星谱与预期不符，取消编辑")
            return self.cancel(context), False
        ok, saved = self.confirm(context)
        if saved:
            for old, new in swaps:
                logger.debug(f"将{old.name} Lv.{old.level}换成{new.name} Lv.{new.level}")
        return ok, saved

    def partner_name(self, context, male):
        frame = self.frame(context)
        if frame is None:
            return ""
        result = self.read(context, "智能编队卡面文字", frame, roi=[20, 120, 420, 80], expected=[male])
        if not result or not result.hit:
            return ""
        text = re.sub(r"\s+", "", result.best_result.text)
        return text.removeprefix(male).lstrip("·•.：:").replace("－", "-") if text.startswith(male) else ""

    def wait_for_partner(self, context, male, expected=""):
        # 点选后先等身份动画，再用两次连续读数排除过渡画面。
        if expected:
            sleep(1.2)
        until = monotonic() + 5
        previous = ""
        while monotonic() < until and not context.tasker.stopping:
            current = self.partner_name(context, male)
            if current and current == previous and (not expected or current == expected):
                return current
            previous = current
            sleep(0.2)
        return ""

    def choose_partner(self, context, male, preferred=""):
        if not self.run_step(context, "智能编队打开搭档页"):
            return self.wait_for(context, edit=False, timeout=1) is not None
        current = self.wait_for_partner(context, male)
        if not current and self.wait_for(context, edit=False, timeout=0.8) is not None:
            if preferred:
                plain(f"未打开{male}搭档页，保留现有搭档")
            return True
        if not current:
            if preferred:
                plain(f"未确认{male}当前搭档，保留现有搭档")
            return self.cancel(context)
        if current == preferred:
            return self.cancel(context)
        targets = (preferred,) if preferred else PARTNER_ALTERNATIVES.get(current, ())
        for direction in (1, 1, 1, -1, -1, -1, -1):
            if not targets or context.tasker.stopping:
                break
            frame = self.frame(context)
            if frame is None:
                break
            labels = self.read(context, "智能编队卡面文字", frame, roi=[0, 1055, 720, 84], expected=list(targets))
            if labels and labels.hit:
                for target in targets:
                    hit = next((item for item in labels.filtered_results
                                if target in re.sub(r"\s+", "", item.text)), None)
                    if hit is None:
                        continue
                    x, y, width, _ = hit.box
                    label = re.sub(r"\s+", "", hit.text)
                    full_name = next((f"{male}{dot}{target}" for dot in ("·", "•", "") if f"{male}{dot}{target}" in label),
                                     target)
                    center = x + int(width * (label.index(full_name) + len(full_name) / 2) / len(label))
                    if self.click(context, center, y - 74) and self.wait_for_partner(context, male, target):
                        if self.run_step(context, "智能编队保存搭档"):
                            plain(f"选择{male}搭档 {target}")
                            return True
                        return False
                    # 未核对到目标，退出编辑并保持原搭档。锁定身份不会被保存。
                    if preferred:
                        plain(f"未确认{male}搭档 {preferred}，保留 {current}")
                    return self.cancel(context)
            start, end = (645, 115) if direction > 0 else (115, 645)
            if not context.tasker.controller.post_swipe(start, 1005, end, 1005, 450).wait().status.succeeded:
                break
            sleep(1)
        if preferred:
            plain(f"未确认{male}搭档 {preferred}，保留 {current}")
        return self.cancel(context)

    def alternate_partner(self, context, male):
        return self.choose_partner(context, male)

    def check_archive(self, context, policy):
        path = roster_path(policy)
        status, _ = read_archive(path)
        if status == "不可读":
            status, _ = read_archive(path)
        scan = status != "不可读" and (status != "有效" or policy.get("更新思念数据库", False))
        changes = {
            "思念档案进入总览": {"enabled": scan},
            "保存思念档案": {"attach": {"日卡": "", "月卡": "", "日卡待复核": [], "月卡待复核": []}},
        }
        if status == "缺档":
            logger.warning("智能编队尚未建档，前往思念页面建立档案")
        elif status == "损坏":
            plain("前往思念页面建立智能编队档案")
        elif scan:
            plain("前往思念页面更新智能编队档案")
        elif status == "不可读":
            logger.warning("档案无法读取，保留编队")
            changes.update({
                "智能编队选卡": {"enabled": False},
                "智能编队比较芯核": {"enabled": False},
            })
        return context.override_pipeline(changes)

    def restore_album(self, context, role, switched):
        # 筛选随退出总览自动清除。异常停在筛选弹窗时先退回列表。
        frame = self.frame(context)
        if frame is None:
            return False
        panel = context.run_recognition("思念档案应用筛选", frame)
        if panel and panel.hit and not self.album_step(context, "应用筛选"):
            return False
        restored = True
        if switched:
            current = self.current_album_layout(context)
            if current == "空":
                # 末组无卡时没有卡名可定位，按本次已确认的切换记录还原一次。
                restored = self.album_step(context, "切换布局")
            elif current == "正方形":
                restored = self.album_step(context, "切换布局") and self.current_album_layout(context) == "长方形"
            else:
                restored = current == "长方形"
        if role != ROLE_TABS[0] and not self.album_step(context, "选择男主", role):
            return False
        return restored

    def scan_album(self, context):
        frame = self.frame(context)
        role = selected_role(frame) if frame is not None else None
        if role is None:
            logger.warning("未识别思念页面角色")
            return False
        switched = False
        try:
            if role != ROLE_TABS[0] and not self.album_step(context, "选择男主", ROLE_TABS[0]):
                return False
            # 各组单独限定星级，保留用户当前排序，整个流程不操作排序下拉框。
            if not self.album_step(context, "初始化筛选"):
                return False
            original = self.current_album_layout(context)
            if original == "长方形":
                switched = True
                if not self.album_step(context, "切换布局") or self.current_album_layout(context) != "正方形":
                    logger.warning("未切换到正方形布局")
                    return False
            elif original != "正方形":
                logger.warning("未识别思念布局")
                return False
            complete = self.read_archive_slot(context, "日卡") and self.read_archive_slot(context, "月卡")
        finally:
            restored = not context.tasker.stopping and self.restore_album(context, role, switched)
            if not restored:
                logger.warning("思念页面未恢复")
        return complete and restored

    def read_archive_slot(self, context, slot):
        pool = self.read_open_pool(context, slot)
        if context.tasker.stopping:
            return False
        if pool is None:
            logger.warning("日冕思念扫描未完成" if slot == "日卡" else "月晖思念扫描未完成")
            return False
        data = json.dumps({name: asdict(card) for name, card in pool.cards.items()}, ensure_ascii=False)
        return context.override_pipeline({"保存思念档案": {"attach": {
            slot: data, f"{slot}待复核": pool.unconfirmed,
        }}})

    def finish_archive(self, context, policy):
        path = roster_path(policy)
        status, people = read_archive(path)
        saved = context.get_node_data("保存思念档案")["attach"]
        complete = all(saved.get(slot) for slot in ("日卡", "月卡"))
        pools = {}
        for slot in ("日卡", "月卡"):
            grouped = defaultdict(dict)
            for name, card in json.loads(saved.get(slot) or "{}").items():
                male = next((role for role in MALES if name.startswith(role)), None)
                if male:
                    grouped[male][name] = Memory(**card)
            for name in saved.get(f"{slot}待复核", []):
                male = next((role for role in MALES if name.startswith(role)), None)
                if male:
                    grouped.pop(male, None)
                    logger.warning(f"{name}未读清，保留{male}原有{slot}记录")
            pools[slot] = grouped if complete else {}
        if context.tasker.stopping:
            return False
        merged, updated, retained = refresh_archive(people, pools, verified=True)
        if updated and status != "不可读":
            if save_archive(path, merged):
                for slot, label in (("日卡", "日冕"), ("月卡", "月晖")):
                    counts = []
                    for male in MALES:
                        if slot in updated.get(male, ()):
                            rarity = Counter(card.stars for card in pools[slot][male].values())
                            counts.append(f"{male} {rarity.total()} 张（四星 {rarity[4]}、五星 {rarity[5]}）")
                    kept = [male for male in MALES if slot in retained.get(male, ())]
                    if counts:
                        plain(f"已更新{label}思念 {'、'.join(counts)}")
                    if kept:
                        plain(f"{label}保留旧档记录 {'、'.join(kept)}")
                return True
            logger.warning("保存失败，沿用原档" if people else "保存失败，保留编队")
        elif status == "不可读":
            logger.warning("档案无法读取，保留编队")
        else:
            logger.warning("思念扫描失败，沿用原档" if people else "思念扫描失败，保留编队")
        if people:
            return True
        return context.override_pipeline({
            "智能编队选卡": {"enabled": False},
            "智能编队比较芯核": {"enabled": False},
        })

    def rebuild_open_team(self, context, policy):
        frame = self.open_editor(context)
        if frame is None:
            return False, "", ""
        for _ in range(4):
            wanted = Counter(swatch(frame, x, 148) for x in range(63, 196, 26))
            wanted.pop(None, None)
            if wanted:
                break
            sleep(0.55)
            frame = self.wait_for(context, edit=True, timeout=2)
            if frame is None:
                return False, "", ""
        original, _, _ = self.read_page(context, frame)
        original = original or ""
        if not wanted:
            return self.cancel(context), original, original
        path = roster_path(policy)
        status, people = read_archive(path)
        if status == "不可读":
            status, people = read_archive(path)
        if status == "不可读":
            logger.warning("档案无法读取，保留编队")
            return self.cancel(context), original, original
        candidates = archive_lineups(people, wanted)
        if policy.get("启用男主优先级"):
            tried = set(policy.get("已战败男主", "").split())
            if candidates and set(candidates) <= tried:
                tried.clear()
                if not context.override_pipeline({"智能编队配置": {"attach": {"已战败男主": ""}}}):
                    self.cancel(context)
                    return False, original, original
            order = sorted(male_order(policy), key=lambda male: male in tried)
        else:
            order = sorted(candidates, key=lambda male: candidates[male][0], reverse=True)
        needs_clear = True
        for male in order:
            if male not in candidates:
                continue
            if male == original:
                break
            plan = candidates[male]
            rejected = set()
            for attempt in range(2):
                report_lineup(wanted, male, plan[1], "第二编队" if policy.get("续战") else "")
                if needs_clear and not self.clear_lineup(context):
                    return self.cancel(context), original, original
                if self.place_lineup(context, male, plan[1], rejected=rejected):
                    ok, saved = self.confirm(context)
                    if saved:
                        logger.info(f"选择{male}编队")
                    return ok, original, male if saved else original
                needs_clear = True
                if context.tasker.stopping:
                    return False, original, original
                if attempt or not rejected:
                    break
                plan = archive_lineups({male: people[male]}, wanted, rejected).get(male)
                if not plan:
                    break
        return self.cancel(context), original, original

    def apply_detail_lineups(self, context, policy):
        lineups = json.loads(policy["轨道档案计划"] or "[]")
        resume = policy.get("续战")
        dual = context.get_node_data("轨道选择第一队")["enabled"]
        if resume:
            lineups = [lineup for lineup in lineups if lineup[0] == 1]
        pending, applied = [], {}
        for index, male, cards in lineups:
            if (dual or resume) and not self.switch_team(context, index):
                return False
            ok, saved = self.apply_lineup(context, male, cards)
            if not ok:
                return False
            if saved:
                applied[index] = male
            else:
                pending.append((index, male, cards))
        if dual and pending and applied:
            # 另一队改编保存后，可能已经让出第一次不可上阵的卡。
            for index, male, cards in pending:
                if not self.switch_team(context, index):
                    return False
                ok, saved = self.apply_lineup(context, male, cards)
                if not ok:
                    return False
                if saved:
                    applied[index] = male
        for index, _, _ in pending:
            if index not in applied:
                label = ("第一编队", "第二编队")[index] if dual or resume else ""
                plain(f"{label}未能应用预计阵容，保留原编队")
        failures = context.get_hit_count("轨道战斗失败")
        primary = 1 if resume else 0
        male = applied.get(primary, "")
        partners = json.loads(policy.get("轨道计划搭档") or "{}")
        recheck = len(applied) != len(lineups)
        for index, role in applied.items():
            retry = failures and index == primary and (
                policy.get("限定男主") or role in policy.get("已战败男主", "").split()
            )
            target = partners.get(str(index))
            if not retry and not target:
                continue
            selected = not dual or self.switch_team(context, index)
            if selected:
                selected = (self.alternate_partner(context, role) if retry
                            else self.choose_partner(context, role, target))
            if not selected:
                if not self.recover_team(context):
                    return False
                plain("搭档切换未完成，沿用当前搭档")
                recheck = True
                break
        if recheck:
            if not self.verify_teams(context, dual, resume):
                return False
        elif dual and not self.switch_team(context, 1):
            if not self.recover_team(context) or not self.verify_teams(context, dual, resume):
                return False
        return context.override_pipeline({
            "智能编队配置": {"attach": {"本场男主": male}},
            "智能编队比较芯核": {"enabled": bool(applied and policy.get("自动推荐芯核") and failures < 2)},
        })

    def run(self, context, argv):
        policy = context.get_node_data("智能编队配置")["attach"]
        if argv.node_name == "检查思念档案":
            return self.RunResult(success=self.check_archive(context, policy))
        if argv.node_name == "扫描思念总览":
            return self.RunResult(success=self.scan_album(context))
        if argv.node_name == "保存思念档案":
            return self.RunResult(success=self.finish_archive(context, policy))
        if argv.node_name == "轨道应用档案编队":
            return self.RunResult(success=self.apply_detail_lineups(context, policy))
        if argv.node_name == "智能编队选卡" and "轨道档案计划" in policy:
            return self.RunResult(success=True)
        if not policy.get("优先匹配战场星谱"):
            return self.RunResult(success=True)
        dual = context.get_node_data("轨道选择第一队")["enabled"]
        failures = context.get_hit_count("轨道战斗失败")
        if not dual and not policy.get("限定男主") and policy.get("男主范围") == "所有男主都用":
            ok, original_male, selected_male = self.rebuild_open_team(context, policy)
            if not ok:
                return self.RunResult(success=False)
            if failures and selected_male and (selected_male == original_male
                                                or selected_male in policy.get("已战败男主", "").split()):
                if not self.alternate_partner(context, selected_male):
                    return self.RunResult(success=False)
            return self.RunResult(success=context.override_pipeline({
                "智能编队比较芯核": {"enabled": bool(policy.get("自动推荐芯核") and failures < 2 and selected_male)},
                "智能编队配置": {"attach": {"本场男主": selected_male}},
            }))
        first_team = dual and context.get_anchor("智能选卡后续") == "轨道选择第二队"
        active_team = (1 if first_team else 2) if dual else None
        ok, team = self.scan(context, policy, active_team)
        if not ok:
            return self.RunResult(success=False)
        if first_team:
            return self.RunResult(success=context.override_pipeline({
                "智能编队配置": {"attach": {"第一队卡表": json.dumps(team, ensure_ascii=False)}}
            }))
        teams = [json.loads(policy.get("第一队卡表") or "null"), team] if dual else [team]
        original_male = team["male"] if team else ""
        selected_male = original_male
        current = int(dual)
        new_lineups = joint_lineups(teams, policy, prefer_second=not failures) if dual else ()
        if new_lineups:
            report_joint_lineups(teams, new_lineups)
        changed_jointly = False
        for index, male, cards in new_lineups:
            existing = teams[index]
            if {name for group in cards.values() for name in group} == set(existing["equipped"]):
                continue
            if current != index and not self.switch_team(context, index):
                return self.RunResult(success=False)
            current = index
            ok, changed = self.apply_lineup(context, male, cards)
            if not ok:
                return self.RunResult(success=False)
            if changed:
                existing["male"] = male
                changed_jointly = True
        if team and not dual:
            candidates = archive_lineups(team["archive"], Counter(team["wanted"]))
            order = male_order(policy)
            if policy.get("限定男主"):
                order = (policy["限定男主"],)
            elif policy.get("启用男主优先级"):
                tried = set(policy.get("已战败男主", "").split())
                if candidates and set(candidates) <= tried:
                    tried.clear()
                    if not context.override_pipeline({"智能编队配置": {"attach": {"已战败男主": ""}}}):
                        return self.RunResult(success=False)
                order = tuple(name for name in order if name not in tried) + tuple(
                    name for name in order if name in tried)
            else:
                order = tuple(sorted(candidates, key=lambda male: candidates[male][0], reverse=True))
            for male in order:
                if male not in candidates:
                    continue
                if male == team["male"]:
                    break
                report_lineup(team["wanted"], male, candidates[male][1], "第二编队" if policy.get("续战") else "")
                ok, changed = self.apply_lineup(context, male, candidates[male][1])
                if not ok:
                    return self.RunResult(success=False)
                if changed:
                    logger.info(f"选择{male}编队")
                    selected_male = male
                    teams = []
                    break
        plans = plan_teams(teams, prefer_second=not failures) if teams and not changed_jointly else {}
        if dual and not new_lineups:
            report_joint_lineups(teams, swaps=plans)
        swaps_count = sum(map(len, plans.values()))
        logger.debug(f"计划更换 {swaps_count} 张月卡" if swaps_count else "保留现有月卡")
        for index, swaps in plans.items():
            if not swaps:
                continue
            existing = teams[index]
            label = ("第一编队", "第二编队")[index] if dual else ("第二编队" if policy.get("续战") else "")
            if not dual or new_lineups or not existing["equipped"]:
                heading = f"{label}战场星谱" if label else "战场星谱"
                plain(f"{heading} {format_spectrum(existing['wanted'])}")
                plain(f"预计上阵 {existing['male']}")
                plain(f"预计换入月晖 {'、'.join(new.name.removeprefix(existing['male']) for _, new in swaps)}")
            if dual and current != index and not self.switch_team(context, index):
                return self.RunResult(success=False)
            current = index
            ok, _ = self.apply_plan(context, teams[index], swaps)
            if not ok:
                return self.RunResult(success=False)
        if dual and current != 1 and not self.switch_team(context, 1):
            return self.RunResult(success=False)
        if failures:
            retry_team = teams[0] if dual and teams else team
            retry_male = retry_team["male"] if dual and retry_team else selected_male
            if retry_male and (dual or retry_male == original_male
                               or retry_male in policy.get("已战败男主", "").split()):
                if dual and not self.switch_team(context, 0):
                    return self.RunResult(success=False)
                if not self.alternate_partner(context, retry_male):
                    return self.RunResult(success=False)
                if dual and not self.switch_team(context, 1):
                    return self.RunResult(success=False)
        can_compare = (
            policy.get("自动推荐芯核")
            and failures < 2
            and team is not None
        )
        return self.RunResult(success=context.override_pipeline({
            "智能编队比较芯核": {"enabled": can_compare},
            "智能编队配置": {"attach": {"本场男主": selected_male}},
        }))
